
import fitz
import os
from PIL import Image
import io
from compressor import compress_pdf

def create_png_pdf(filename):
    print(f"Generating {filename} with PNG image...")
    doc = fitz.open()
    page = doc.new_page()
    
    # Create a random RGB image and save as PNG
    img = Image.effect_mandelbrot((500, 500), (-3, -2.5, 2, 2.5), 100)
    img_byte_arr = io.BytesIO()
    img.save(img_byte_arr, format='PNG')
    img_bytes = img_byte_arr.getvalue()
    
    # Insert as PNG (PyMuPDF will set Filter=FlateDecode)
    page.insert_image(page.rect, stream=img_bytes)
    doc.save(filename)
    doc.close()
    print(f"Created. Size: {os.path.getsize(filename)} bytes")

def test_corruption():
    test_file = "test_png_source.pdf"
    output_file = "test_png_out.pdf"
    
    create_png_pdf(test_file)
    
    # Compress
    # This should trigger the bug because the source is PNG (Flate)
    # but we are writing JPEG bytes to the stream using update_stream
    print("Compressing...")
    success, msg = compress_pdf(test_file, output_file, level=2)
    
    if success:
        print("Compression successful (no exception). Checking PDF validity...")
        try:
            doc = fitz.open(output_file)
            page = doc[0]
            # Try to load the image
            img_list = page.get_images()

            if not img_list:
                print("FAIL: No images found in output!")
            else:
                xref = img_list[0][0]
                try:
                    # Check dictionary
                    stream_ref = doc.xref_object(xref)
                    print(f"Stream Object: {stream_ref}")
                    
                    if "/FlateDecode" in stream_ref and "/DCTDecode" not in stream_ref:
                         print("FAIL: Stream still has FlateDecode filter but contains JPEG data!")
                    elif "/DCTDecode" in stream_ref:
                         print("SUCCESS: Stream has DCTDecode filter.")
                    else:
                         print("WARNING: Unknown filter state.")

                    pix = fitz.Pixmap(doc, xref)
                    print(f"SUCCESS: Image loaded. Size: {pix.width}x{pix.height}")
                except Exception as e:
                    print(f"FAIL: Could not load image from output PDF: {e}")
            doc.close()
        except Exception as e:
            print(f"FAIL: Could not open output PDF: {e}")
    else:
        print(f"Compression failed: {msg}")

    # Cleanup
    try:
        os.remove(test_file)
        if os.path.exists(output_file):
            os.remove(output_file)
    except:
        pass

if __name__ == "__main__":
    test_corruption()
