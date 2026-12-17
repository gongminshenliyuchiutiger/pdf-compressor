import concurrent.futures
import io
import os
import shutil
import tempfile
import pypdf
from pypdf.generic import NameObject, NumberObject
from PIL import Image, ImageFile

# 允許載入略微截斷的圖片，避免單張損壞圖片導致整份 PDF 壓縮失敗
ImageFile.LOAD_TRUNCATED_IMAGES = True

# 圖片內部並行壓縮執行緒數（Pillow 的縮放與 JPEG 編碼會釋放 GIL，可吃滿多核心）
_IMG_WORKERS = min(os.cpu_count() or 4, 8)


def _prepare_rgb_image(pil_img: Image.Image) -> Image.Image:
    """將含有透明度或特殊色彩空間的圖片安全轉換為白底 RGB。"""
    mode = pil_img.mode
    if mode in ("RGBA", "LA") or (mode == "P" and "transparency" in pil_img.info):
        rgba = pil_img.convert("RGBA")
        background = Image.new("RGB", rgba.size, (255, 255, 255))
        background.paste(rgba, mask=rgba.split()[3])
        return background
    if mode != "RGB":
        return pil_img.convert("RGB")
    return pil_img


def _get_image_policy(
    width: int,
    height: int,
    level: int,
    downsample: bool,
    extreme: bool,
    custom_quality=None,
    custom_max_dim=None,
):
    """
    依據壓縮層級與選項決定是否重壓縮圖片、目標最大邊長與 JPEG 品質。
    回傳: (should_compress, max_dim, quality)
    """
    if custom_quality is not None and custom_max_dim is not None:
        return True, custom_max_dim, custom_quality

    max_side = max(width, height)

    if extreme:
        return True, 800, 40

    if downsample:
        return True, 1000, 52

    if level == 2:
        if max_side > 300:
            return True, 1200, 62
        return False, max_side, 80

    if level == 1:
        if max_side > 1200:
            return True, 1200, 78
        if max_side > 600:
            return True, max_side, 80
        return False, max_side, 80

    # level == 0 (快速壓縮)：不重編碼圖片，僅做 PDF 結構與串流壓縮
    return False, max_side, 85


def _get_raw_image_bytes_len(raw_obj) -> int:
    """取得圖片 XObject 在 PDF 內實際佔用的位元組數（含 SMask）。"""
    total = 0
    try:
        if hasattr(raw_obj, "_data") and raw_obj._data:
            total = len(raw_obj._data)
        smask = raw_obj.get("/SMask")
        if smask is not None:
            smask_obj = smask.get_object()
            if hasattr(smask_obj, "_data") and smask_obj._data:
                total += len(smask_obj._data)
    except Exception:
        pass
    return total


def _encode_single_image(task):
    """
    工作執行緒函式：單次解碼轉換、高速雙線性縮放與單次 JPEG 編碼。
    回傳: (ref_key, jpeg_bytes, target_w, target_h) 或 None（若不需替換）
    """
    ref_key, pil_img, orig_len, max_dim, quality = task
    try:
        orig_w, orig_h = pil_img.size
        if orig_w <= 0 or orig_h <= 0:
            return None

        rgb_img = _prepare_rgb_image(pil_img)

        is_resized = False
        target_w, target_h = orig_w, orig_h
        if max(orig_w, orig_h) > max_dim:
            scale = max_dim / max(orig_w, orig_h)
            target_w = max(1, int(round(orig_w * scale)))
            target_h = max(1, int(round(orig_h * scale)))
            # BILINEAR 較 LANCZOS 快 3-4 倍，縮小掃描/課本圖片視覺差異極微
            rgb_img = rgb_img.resize((target_w, target_h), Image.Resampling.BILINEAR)
            is_resized = True

        buf = io.BytesIO()
        # 單次編碼，關閉緩慢的雙 pass Huffman optimize 以大幅提速
        rgb_img.save(buf, format="JPEG", quality=quality, subsampling="4:2:0")
        jpeg_bytes = buf.getvalue()

        if is_resized or orig_len == 0 or len(jpeg_bytes) < orig_len:
            return (ref_key, jpeg_bytes, target_w, target_h)
        return None
    except Exception:
        return None


def _apply_jpeg_to_xobject(raw_obj, jpeg_bytes: bytes, width: int, height: int):
    """直接將已編碼好的 JPEG 位元組寫入 PDF 圖片 XObject，零二次編碼。"""
    raw_obj._data = jpeg_bytes
    raw_obj[NameObject("/Filter")] = NameObject("/DCTDecode")
    raw_obj[NameObject("/ColorSpace")] = NameObject("/DeviceRGB")
    raw_obj[NameObject("/BitsPerComponent")] = NumberObject(8)
    raw_obj[NameObject("/Width")] = NumberObject(width)
    raw_obj[NameObject("/Height")] = NumberObject(height)
    raw_obj[NameObject("/Length")] = NumberObject(len(jpeg_bytes))
    for key in ("/SMask", "/Mask", "/DecodeParms", "/Decode", "/ImageMask"):
        if key in raw_obj:
            del raw_obj[key]


def _collect_unique_images(writer: pypdf.PdfWriter, is_cancelled_fn=None):
    """
    掃描整份 PDF 並擷取所有不重複的圖片（只解碼一次，供後續多核心壓縮或目標大小快速重試共用）。
    回傳: dict[ref_key] = (raw_obj, pil_img, orig_len)
    """
    unique_images = {}
    for page in writer.pages:
        if is_cancelled_fn and is_cancelled_fn():
            return unique_images
        try:
            images = list(page.images)
        except Exception:
            continue

        for img in images:
            ref = getattr(img, "indirect_reference", None)
            if ref is None:
                continue
            ref_key = (ref.idnum, ref.generation)
            if ref_key in unique_images:
                continue
            try:
                pil_img = img.image
                if pil_img is None:
                    continue
                pil_img.load()  # 立即讀入記憶體，確保多執行緒安全
                raw_obj = ref.get_object()
                orig_len = _get_raw_image_bytes_len(raw_obj)
                unique_images[ref_key] = (raw_obj, pil_img, orig_len)
            except Exception:
                continue
    return unique_images


def _run_parallel_image_pass(
    unique_images: dict,
    level: int,
    downsample: bool,
    extreme: bool,
    custom_quality=None,
    custom_max_dim=None,
    is_cancelled_fn=None,
    progress_callback=None,
    pct_start: int = 15,
    pct_end: int = 80,
    pass_label: str = "壓縮圖片",
):
    """以多執行緒並行壓縮所有不重複圖片，並即時寫回 PDF 物件。"""
    tasks = []
    for ref_key, (raw_obj, pil_img, orig_len) in unique_images.items():
        w, h = pil_img.size
        should_comp, max_dim, quality = _get_image_policy(
            w, h, level, downsample, extreme, custom_quality, custom_max_dim
        )
        if should_comp:
            tasks.append((ref_key, pil_img, orig_len, max_dim, quality))

    total = len(tasks)
    if total == 0:
        if progress_callback:
            progress_callback(pct_end, "最佳化文件結構…")
        return

    done = 0
    step_report = max(1, total // 20)

    if total <= 3:
        for t in tasks:
            if is_cancelled_fn and is_cancelled_fn():
                return
            res = _encode_single_image(t)
            if res is not None:
                ref_key, jpeg_bytes, tw, th = res
                _apply_jpeg_to_xobject(unique_images[ref_key][0], jpeg_bytes, tw, th)
            done += 1
            if progress_callback:
                pct = pct_start + int((pct_end - pct_start) * done / total)
                progress_callback(pct, f"{pass_label} ({done} / {total})…")
        return

    with concurrent.futures.ThreadPoolExecutor(max_workers=_IMG_WORKERS) as pool:
        futures = [pool.submit(_encode_single_image, t) for t in tasks]
        for fut in concurrent.futures.as_completed(futures):
            if is_cancelled_fn and is_cancelled_fn():
                pool.shutdown(wait=False, cancel_futures=True)
                return
            res = fut.result()
            if res is not None:
                ref_key, jpeg_bytes, tw, th = res
                _apply_jpeg_to_xobject(unique_images[ref_key][0], jpeg_bytes, tw, th)
            done += 1
            if progress_callback and (done % step_report == 0 or done == total):
                pct = pct_start + int((pct_end - pct_start) * done / total)
                progress_callback(pct, f"{pass_label} ({done} / {total})…")


def _write_writer_to_temp(writer: pypdf.PdfWriter, out_dir: str) -> tuple[str, int]:
    """將 PdfWriter 安全寫入暫存檔並回傳 (temp_path, size_bytes)。"""
    os.makedirs(out_dir, exist_ok=True)
    fd, temp_path = tempfile.mkstemp(prefix=".pdfcomp_", suffix=".tmp", dir=out_dir)
    os.close(fd)
    with open(temp_path, "wb") as f:
        writer.write(f)
    return temp_path, os.path.getsize(temp_path)


def _finalize_structure(writer: pypdf.PdfWriter, level: int, is_cancelled_fn=None):
    """壓縮頁面內容串流並清理冗餘物件（使用快速等級 6 避免耗時過長）。"""
    for page in writer.pages:
        if is_cancelled_fn and is_cancelled_fn():
            return
        try:
            page.compress_content_streams(level=6)
        except Exception:
            pass

    # 只在頁數適中且非快速模式時執行物件去重，避免超大課本純 Python 遍歷卡頓數十秒
    if level >= 1 and len(writer.pages) <= 150:
        try:
            writer.compress_identical_objects(remove_identicals=True, remove_orphans=True)
        except Exception:
            pass


def compress_pdf(
    input_path: str,
    output_path: str,
    level: int = 2,
    downsample: bool = False,
    extreme: bool = False,
    custom_quality: int | None = None,
    custom_max_dim: int | None = None,
    keep_smaller_only: bool = True,
    is_cancelled_fn=None,
    progress_callback=None,
):
    """
    高速壓縮單一 PDF 檔案（多核心圖片壓縮 + 單次編碼直寫）。
    回傳: (success: bool, message: str, orig_size: int, new_size: int)
    """
    orig_size = 0
    new_size = 0
    temp_path = None

    try:
        if not os.path.exists(input_path):
            return False, "找不到來源檔案", 0, 0

        orig_size = os.path.getsize(input_path)
        if orig_size == 0:
            return False, "檔案為空 (0 B)", 0, 0

        if progress_callback:
            progress_callback(5, "讀取 PDF 結構…")

        reader = pypdf.PdfReader(input_path, strict=False)
        if reader.is_encrypted:
            try:
                if reader.decrypt("") == 0:
                    return False, "檔案受密碼保護，無法壓縮", orig_size, 0
            except Exception:
                return False, "檔案受密碼保護，無法壓縮", orig_size, 0

        writer = pypdf.PdfWriter()
        writer.clone_document_from_reader(reader)
        writer.add_metadata({})

        should_process_images = (level > 0) or downsample or extreme or (custom_quality is not None)
        if should_process_images:
            if progress_callback:
                progress_callback(12, "分析內嵌圖片…")
            unique_images = _collect_unique_images(writer, is_cancelled_fn=is_cancelled_fn)
            if is_cancelled_fn and is_cancelled_fn():
                return False, "已取消", orig_size, 0

            _run_parallel_image_pass(
                unique_images,
                level=level,
                downsample=downsample,
                extreme=extreme,
                custom_quality=custom_quality,
                custom_max_dim=custom_max_dim,
                is_cancelled_fn=is_cancelled_fn,
                progress_callback=progress_callback,
                pct_start=18,
                pct_end=82,
            )

        if is_cancelled_fn and is_cancelled_fn():
            return False, "已取消", orig_size, 0

        if progress_callback:
            progress_callback(88, "封裝並寫入檔案…")

        _finalize_structure(writer, level=level, is_cancelled_fn=is_cancelled_fn)

        if is_cancelled_fn and is_cancelled_fn():
            return False, "已取消", orig_size, 0

        out_dir = os.path.dirname(os.path.abspath(output_path))
        temp_path, temp_size = _write_writer_to_temp(writer, out_dir)

        if keep_smaller_only and temp_size >= orig_size:
            os.remove(temp_path)
            temp_path = None
            if os.path.abspath(input_path) != os.path.abspath(output_path):
                shutil.copy2(input_path, output_path)
            new_size = os.path.getsize(output_path)
            if progress_callback:
                progress_callback(100, "完成")
            return True, "已達最佳體積（維持原檔）", orig_size, new_size

        os.replace(temp_path, output_path)
        temp_path = None
        new_size = os.path.getsize(output_path)
        if progress_callback:
            progress_callback(100, "完成")
        return True, "", orig_size, new_size

    except Exception as e:
        if temp_path and os.path.exists(temp_path):
            try:
                os.remove(temp_path)
            except OSError:
                pass
        return False, str(e), orig_size, new_size


def compress_pdf_smart_target(
    input_path: str,
    output_path: str,
    level: int = 1,
    downsample: bool = False,
    target_size_mb: float = 0.0,
    is_cancelled_fn=None,
    progress_callback=None,
):
    """
    極速智慧壓縮入口：
    - 若未指定目標大小，直接執行高速單次壓縮。
    - 若指定目標大小：只讀取並解碼 PDF 圖片【一次】留在記憶體中，
      依第 1 次結果與目標差距直接估算最佳品質／解析度，最多只需 1~3 次極速記憶體重壓，
      避免反覆讀檔與重跑昂貴物件掃描。
    """
    if target_size_mb <= 0:
        return compress_pdf(
            input_path,
            output_path,
            level=level,
            downsample=downsample,
            is_cancelled_fn=is_cancelled_fn,
            progress_callback=progress_callback,
        )

    orig_size = 0
    temp_path = None
    best_tmp = None

    try:
        if not os.path.exists(input_path):
            return False, "找不到來源檔案", 0, 0

        orig_size = os.path.getsize(input_path)
        if orig_size == 0:
            return False, "檔案為空 (0 B)", 0, 0

        target_bytes = int(target_size_mb * 1024 * 1024)

        if progress_callback:
            progress_callback(5, "讀取 PDF 結構…")

        reader = pypdf.PdfReader(input_path, strict=False)
        if reader.is_encrypted:
            try:
                if reader.decrypt("") == 0:
                    return False, "檔案受密碼保護，無法壓縮", orig_size, 0
            except Exception:
                return False, "檔案受密碼保護，無法壓縮", orig_size, 0

        writer = pypdf.PdfWriter()
        writer.clone_document_from_reader(reader)
        writer.add_metadata({})

        if progress_callback:
            progress_callback(12, "分析並快取內嵌圖片…")

        # 僅解碼所有原始圖片一次，後續調整品質皆直接從記憶體原圖重壓（零二次劣化、極快！）
        unique_images = _collect_unique_images(writer, is_cancelled_fn=is_cancelled_fn)
        if is_cancelled_fn and is_cancelled_fn():
            return False, "已取消", orig_size, 0

        # 先做一次快速串流壓縮
        for page in writer.pages:
            if is_cancelled_fn and is_cancelled_fn():
                return False, "已取消", orig_size, 0
            try:
                page.compress_content_streams(level=6)
            except Exception:
                pass

        out_dir = os.path.dirname(os.path.abspath(output_path))
        os.makedirs(out_dir, exist_ok=True)

        # 第 1 輪：依照使用者勾選的設定執行（若選快速且沒降採樣但原檔遠大於目標，直接啟動適度圖片壓縮省一輪）
        first_level = level
        first_down = downsample
        if level == 0 and not downsample and orig_size > target_bytes * 1.15:
            first_level = 1

        _run_parallel_image_pass(
            unique_images,
            level=first_level,
            downsample=first_down,
            extreme=False,
            is_cancelled_fn=is_cancelled_fn,
            progress_callback=progress_callback,
            pct_start=18,
            pct_end=58,
            pass_label="壓縮圖片 (第 1 輪)",
        )
        if is_cancelled_fn and is_cancelled_fn():
            return False, "已取消", orig_size, 0

        temp_path, cur_size = _write_writer_to_temp(writer, out_dir)
        best_tmp = temp_path
        best_size = cur_size
        temp_path = None

        # 第 1 輪已達標，直接輸出！
        if best_size <= target_bytes:
            if best_size >= orig_size:
                os.remove(best_tmp)
                best_tmp = None
                if os.path.abspath(input_path) != os.path.abspath(output_path):
                    shutil.copy2(input_path, output_path)
                new_size = os.path.getsize(output_path)
                if progress_callback:
                    progress_callback(100, "完成")
                return True, "已達最佳體積（維持原檔）", orig_size, new_size

            os.replace(best_tmp, output_path)
            best_tmp = None
            if progress_callback:
                progress_callback(100, "完成")
            return True, "", orig_size, best_size

        # 第 2 輪：依據目前大小與目標比例，直接計算一步到位的 (quality, max_dim)
        if unique_images:
            ratio = target_bytes / max(1, best_size)
            if ratio >= 0.80:
                q2, dim2 = 42, 860
            elif ratio >= 0.62:
                q2, dim2 = 34, 760
            elif ratio >= 0.45:
                q2, dim2 = 26, 680
            else:
                q2, dim2 = 20, 580

            _run_parallel_image_pass(
                unique_images,
                level=2,
                downsample=True,
                extreme=True,
                custom_quality=q2,
                custom_max_dim=dim2,
                is_cancelled_fn=is_cancelled_fn,
                progress_callback=progress_callback,
                pct_start=60,
                pct_end=82,
                pass_label="逼近目標大小 (第 2 輪)",
            )
            if is_cancelled_fn and is_cancelled_fn():
                return False, "已取消", orig_size, 0

            temp_path, cur_size = _write_writer_to_temp(writer, out_dir)
            if cur_size < best_size:
                if best_tmp and os.path.exists(best_tmp):
                    os.remove(best_tmp)
                best_tmp = temp_path
                best_size = cur_size
            else:
                os.remove(temp_path)
            temp_path = None

            # 若第 2 輪仍未達標，執行最後 1 輪極限壓縮
            if best_size > target_bytes and (q2 > 18 or dim2 > 520):
                _run_parallel_image_pass(
                    unique_images,
                    level=2,
                    downsample=True,
                    extreme=True,
                    custom_quality=18,
                    custom_max_dim=520,
                    is_cancelled_fn=is_cancelled_fn,
                    progress_callback=progress_callback,
                    pct_start=84,
                    pct_end=96,
                    pass_label="極限壓縮 (最後嘗試)",
                )
                if is_cancelled_fn and is_cancelled_fn():
                    return False, "已取消", orig_size, 0

                temp_path, cur_size = _write_writer_to_temp(writer, out_dir)
                if cur_size < best_size:
                    if best_tmp and os.path.exists(best_tmp):
                        os.remove(best_tmp)
                    best_tmp = temp_path
                    best_size = cur_size
                else:
                    os.remove(temp_path)
                temp_path = None

        # 最終防呆：絕不輸出比原檔更大的檔案
        if best_size >= orig_size:
            if best_tmp and os.path.exists(best_tmp):
                os.remove(best_tmp)
                best_tmp = None
            if os.path.abspath(input_path) != os.path.abspath(output_path):
                shutil.copy2(input_path, output_path)
            new_size = os.path.getsize(output_path)
            if progress_callback:
                progress_callback(100, "完成")
            return True, "已達最佳體積（維持原檔）", orig_size, new_size

        os.replace(best_tmp, output_path)
        best_tmp = None
        if progress_callback:
            progress_callback(100, "完成")

        if best_size <= target_bytes:
            return True, "", orig_size, best_size
        return True, f"已盡力壓縮（目標 {target_size_mb:.1f} MB）", orig_size, best_size

    except Exception as e:
        return False, str(e), orig_size, 0
    finally:
        for p in (temp_path, best_tmp):
            if p and os.path.exists(p):
                try:
                    os.remove(p)
                except OSError:
                    pass
