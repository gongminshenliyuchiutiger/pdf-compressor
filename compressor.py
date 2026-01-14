import os
import fitz  # PyMuPDF
import io
try:
    from PIL import Image
    HAS_PILLOW = True
except ImportError:
    HAS_PILLOW = False



def compress_pdf(input_path, output_path, level=2, downsample=False, extreme=False):
    """
    Compresses a single PDF file using PyMuPDF and Pillow.
    
    Args:
        input_path (str): Path to the source PDF.
        output_path (str): Path to save the compressed PDF.
        level (int): Compression level.
                     0 = Fast (garbage=0, deflate=True, no image re-compress)
                     1 = Standard (garbage=2, deflate=True, optimize images > 1000px, JPEG Q80)
                     2 = Max (garbage=4, deflate=True, optimize all images > 300px, JPEG Q60)
        downsample (bool): If True, force max dimension 1000px and JPEG Q50.
        extreme (bool): If True, force max dimension 800px and JPEG Q40 (Desperate mode).
        
    Returns:
        bool: True if successful, False otherwise.
        str: Error message if failed.
        int: Original file size in bytes.
        int: New file size in bytes.
    """
    orig_size = 0
    new_size = 0
    
    try:
        if not os.path.exists(input_path):
            return False, "檔案不存在 (File not found)", 0, 0
            
        orig_size = os.path.getsize(input_path)
        doc = fitz.open(input_path)
        
        # Optimization: Strip Metadata
        doc.set_metadata({})
        doc.set_toc([]) # Clear Table of Contents/Bookmarks if any (optional, saves space)
        
        # Only process images if we have Pillow
        # Extreme mode implies processing
        if HAS_PILLOW and (level > 0 or downsample or extreme):

            for page in doc:
                img_list = page.get_images()
                for img in img_list:
                    xref = img[0]
                    smask = img[1] if len(img) > 1 else 0
                    
                    try:
                        # Skip if we can't create pixmap (e.g. stencil masks)
                        try:
                            pix = fitz.Pixmap(doc, xref)
                        except:
                            continue

                        # Handle CMYK / Alpha for Pillow compatibility
                        if pix.n - pix.alpha < 4:       # this is GRAY or RGB
                            pass
                        else:                           # CMYK: convert to RGB first
                            pix = fitz.Pixmap(fitz.csRGB, pix)

                        img_data = pix.tobytes()
                        
                        # Basic validity check
                        if not img_data:
                            continue

                        image = Image.open(io.BytesIO(img_data))
                        
                        # -- Handle SMask (Transparency) --
                        if smask > 0:
                            try:
                                # Load the mask
                                mask_pix = fitz.Pixmap(doc, smask)
                                mask_data = mask_pix.tobytes()
                                mask_image = Image.open(io.BytesIO(mask_data))
                                
                                # Ensure mask is same size (it really should be)
                                if mask_image.size != image.size:
                                    mask_image = mask_image.resize(image.size, Image.Resampling.LANCZOS)
                                
                                # Convert to L (Grayscale) just in case
                                if mask_image.mode != "L":
                                    mask_image = mask_image.convert("L")
                                    
                                # Combine
                                image.putalpha(mask_image)
                            except Exception as ex:
                                print(f"Warning: Failed to load SMask {smask} for image {xref}: {ex}")
                        
                        # -- Decision Logic --
                        should_compress = False
                        target_width = image.width
                        target_height = image.height
                        
                        # Default Quality settings (bumped up per user request)
                        quality = 80
                        
                        # Extreme Mode (Last Resort)
                        if extreme:
                            should_compress = True
                            quality = 40
                            max_dim = 800
                            if image.width > max_dim or image.height > max_dim:
                                scale = max_dim / max(image.width, image.height)
                                target_width = int(image.width * scale)
                                target_height = int(image.height * scale)

                        # Downsample Mode (Aggressive for screen)
                        elif downsample:
                            should_compress = True
                            quality = 50
                            max_dim = 1000
                            if image.width > max_dim or image.height > max_dim:
                                scale = max_dim / max(image.width, image.height)
                                target_width = int(image.width * scale)
                                target_height = int(image.height * scale)
                        
                        # Max Mode
                        elif level == 2: 
                            # Re-compress almost everything > 300px
                            if image.width > 300 or image.height > 300:
                                should_compress = True
                                quality = 60
                                max_dim = 1200
                                if image.width > max_dim or image.height > max_dim:
                                    scale = max_dim / max(image.width, image.height)
                                    target_width = int(image.width * scale)
                                    target_height = int(image.height * scale)
                                
                        # Standard Mode
                        elif level == 1: 
                            # Resize if very large
                            if image.width > 1200 or image.height > 1200:
                                should_compress = True
                                max_dim = 1200
                                scale = max_dim / max(image.width, image.height)
                                target_width = int(image.width * scale)
                                target_height = int(image.height * scale)
                            # Re-compress mid-sized images (e.g. uncompressed screenshots)
                            elif image.width > 600 or image.height > 600:
                                should_compress = True
                                # Keep original dimensions, just re-encode
                                quality = 80

                        if not should_compress:
                            continue
                            
                        # -- Perform Resize --
                        if target_width != image.width or target_height != image.height:
                            image = image.resize((target_width, target_height), Image.Resampling.LANCZOS)
                        

                        # -- Format Selection (Transparency Handling) --
                        # Check if image has transparency
                        is_transparent = False
                        if image.mode in ("RGBA", "LA") or (image.mode == "P" and "transparency" in image.info):
                            is_transparent = True
                        
                        buffer = io.BytesIO()
                        # Always target JPEG for safety and size, forcing composition on white if needed.
                        output_format = "JPEG"
                        
                        if is_transparent:
                            # Paste on white background to handle transparency safely
                            # This avoids issues where the PDF's existing SMask (transparency mask) 
                            # becomes invalid due to resizing, which would cause black/corrupt images.
                            if image.mode != "RGBA":
                                image = image.convert("RGBA")
                            
                            background = Image.new("RGB", image.size, (255, 255, 255))
                            background.paste(image, mask=image.split()[3]) # Use alpha channel as mask
                            # IMPORTANT: If extreme mode, maybe we convert to grayscale? 
                            # No, stay RGB but low quality.
                            image = background
                            
                            # Use high quality since we are flattened? 
                            # No, use the decided 'quality'
                        
                        # Ensure RGB
                        if image.mode != "RGB":
                            image = image.convert("RGB")
                            
                        image.save(buffer, format="JPEG", quality=quality, optimize=True)
                        
                        new_data = buffer.getvalue()
                        
                        # Optimization: Only update if new size is actually smaller (or resized)
                        is_resized = (target_width != pix.width or target_height != pix.height)
                        
                        if is_resized or len(new_data) < len(img_data):
                            
                            # CRITICAL FIX: explicitly update the stream object to match new data format/size
                            # "update_stream" only updates the data payload, not the dictionary!
                            # We must manually ensure Filter, Width, Height, etc match.
                            
                            # Update the data
                            # compress=False ensures we write raw JPEG bytes, since we set Filter to DCTDecode only.
                            doc.update_stream(xref, new_data, compress=False)
                            
                            # Update the dictionary
                            doc.xref_set_key(xref, "Width", str(target_width))
                            doc.xref_set_key(xref, "Height", str(target_height))
                            
                            # Always JPEG now
                            doc.xref_set_key(xref, "Filter", "/DCTDecode")
                            doc.xref_set_key(xref, "ColorSpace", "/DeviceRGB")
                            doc.xref_set_key(xref, "BitsPerComponent", "8")
                            
                            # Remove SMask if it exists, since we flattened the image
                            # (Otherwise the old mask might still apply to the new opaque image, acting weirdly)
                            doc.xref_set_key(xref, "SMask", "null")
                        
                    except Exception as e:
                        # Log error but continue
                        print(f"Error compressing image xref {xref}: {e}")
                        continue
        
        # Calculate garbage level
        garbage_map = {
            0: 0, 
            1: 2, 
            2: 4 
        }
        g_level = garbage_map.get(level, 2)
        
        temp_output = output_path + ".tmp"
        doc.save(temp_output, garbage=g_level, deflate=True)
        doc.close()
        
        if os.path.exists(output_path):
            try:
                os.remove(output_path)
            except OSError:
                pass 
        os.replace(temp_output, output_path)
        
        if os.path.exists(output_path):
            new_size = os.path.getsize(output_path)
        
        return True, "", orig_size, new_size
    except Exception as e:
        return False, str(e), orig_size, new_size
