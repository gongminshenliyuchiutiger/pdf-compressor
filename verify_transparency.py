
import fitz
import os
from PIL import Image
import io
from compressor import compress_pdf

def create_transparent_pdf(filename):
    print(f"Generating {filename} with Transparent PNG...")
    doc = fitz.open()
    page = doc.new_page()
    
    # Create a RGBA image (Red circle on transparent background)
    img = Image.new("RGBA", (500, 500), (0, 0, 0, 0))
    for x in range(200, 300):
        for y in range(200, 300):
            img.putpixel((x, y), (255, 0, 0, 255))
            
    img_byte_arr = io.BytesIO()
    img.save(img_byte_arr, format='PNG')
    img_bytes = img_byte_arr.getvalue()
    
    page.insert_image(page.rect, stream=img_bytes)
    doc.save(filename)
    doc.close()
    print(f"Created. Size: {os.path.getsize(filename)} bytes")

def test_transparency():
    test_file = "test_trans_source.pdf"
    output_file = "test_trans_out.pdf"
    
    create_transparent_pdf(test_file)
    
    # Compress

    print("Compressing...")
    # This should trigger the transparency handling (composite on white)
    # Use Level 2 (Max) to force it to process 500x500 image (Threshold 300)
    success, msg, orig_size, new_size = compress_pdf(test_file, output_file, level=2)
    
    if success:
        print("Compression successful. Checking output...")
        try:
            doc = fitz.open(output_file)
            page = doc[0]
            img_list = page.get_images()
            xref = img_list[0][0]
            
            # Check if it is JPEG (standard handling for transparency in our logic)
            stream_ref = doc.xref_object(xref)
            print(f"Stream Filter: {stream_ref}")
            
            if "/DCTDecode" in stream_ref:
                print("PASS: Converted to JPEG (should have white background).")
            else:
                print("WARNING: Not JPEG? (Did we change logic?)")

            pix = fitz.Pixmap(doc, xref)
            # Check center pixel (should be red)
            # Check corner pixel (should be white, not black)
            # fitz.Pixmap might need conversion if JPEG
            
            # Note: pix.pixel(x,y) returns tuple. 
            # If JPEG, it might be close to white/red due to compression artifacts.
            
            w, h = pix.width, pix.height
            corner = pix.pixel(0, 0) # Top-left
            center = pix.pixel(w//2, h//2)
            
            print(f"Corner Pixel (should be ~white): {corner}")
            print(f"Center Pixel (should be ~red): {center}")
            
            # Simple check: Corner shouldn't be black (0,0,0)
            if sum(corner) > 500: # 255+255+255 = 765. Black = 0.
                print("PASS: Background is light (likely white).")
            else:
                print("FAIL: Background is dark (likely black/transparent lost).")
                
            doc.close()
        except Exception as e:
            print(f"FAIL: Error inspecting output: {e}")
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
    test_transparency()
