
import fitz
import os
from PIL import Image
import io
from compressor import compress_pdf

def create_large_pdf(filename):
    print(f"Generating {filename} with 2000x2000 image...")
    doc = fitz.open()
    page = doc.new_page()
    
    # Create a complex image
    img = Image.new("RGB", (2000, 2000), (255, 255, 255))
    for x in range(0, 2000, 10):
        for y in range(0, 2000, 10):
            img.putpixel((x, y), (x % 255, y % 255, (x+y) % 255))
            
    img_byte_arr = io.BytesIO()
    img.save(img_byte_arr, format='JPEG', quality=95)
    img_bytes = img_byte_arr.getvalue()
    
    page.insert_image(page.rect, stream=img_bytes)
    doc.save(filename)
    doc.close()
    print(f"Created. Size: {os.path.getsize(filename)} bytes")

def test_extreme():
    test_file = "test_extreme_source.pdf"
    out_max = "out_max.pdf"
    out_extreme = "out_extreme.pdf"
    
    create_large_pdf(test_file)
    
    print("Compressing (Max)...")
    suc1, msg1, orig, size_max = compress_pdf(test_file, out_max, level=2)
    
    print("Compressing (Extreme)...")
    suc2, msg2, orig, size_extreme = compress_pdf(test_file, out_extreme, extreme=True)
    
    print(f"Max Size: {size_max}")
    print(f"Extreme Size: {size_extreme}")
    
    if size_extreme < size_max:
        print("PASS: Extreme mode is smaller than Max mode.")
    else:
        print("FAIL: Extreme mode is NOT smaller.")

    # Cleanup
    try:
        os.remove(test_file)
        os.remove(out_max)
        os.remove(out_extreme)
    except:
        pass

if __name__ == "__main__":
    test_extreme()
