
import fitz
import os
from PIL import Image
import io
from compressor import compress_pdf

def create_medium_pdf(filename):
    print(f"Generating {filename} with 1600x1200 image...")
    doc = fitz.open()
    page = doc.new_page()
    
    # Create a random RGB image
    img = Image.effect_mandelbrot((1600, 1200), (-3, -2.5, 2, 2.5), 100)
    # Convert to bytes
    img_byte_arr = io.BytesIO()
    img.save(img_byte_arr, format='PNG')
    img_bytes = img_byte_arr.getvalue()
    
    page.insert_image(page.rect, stream=img_bytes)
    doc.save(filename)
    doc.close()
    print(f"Created. Size: {os.path.getsize(filename)} bytes")

def test_medium_compression():
    test_file = "test_medium_gen.pdf"
    output_file = "test_medium_out.pdf"
    
    # Create
    create_medium_pdf(test_file)
    original_size = os.path.getsize(test_file)
    
    # Compress Standard (Level 1)
    # Old logic: Threshold 2000 -> would SKIP 1600x1200
    # New logic: Threshold 1200 -> should COMPRESS
    
    print("\nRunning Standard Compression (Level 1)...")
    # Run Standard Compression (Level 1)
    # Now returns 4 values
    success, msg, orig_size, new_size = compress_pdf(test_file, output_file, level=1)
    
    if success:
        new_size = os.path.getsize(output_file)
        ratio = (1 - new_size / original_size) * 100
        print(f"Original: {original_size} bytes")
        print(f"Compressed: {new_size} bytes")
        print(f"Reduction: {ratio:.1f}%")
        
        if ratio > 50:
            print("PASS: Significant compression achieved on medium image.")
        else:
            print("FAIL: Compression insufficient (did logic skip it?).")
    else:
        print(f"FAIL: Compression error: {msg}")

    # Cleanup
    try:
        os.remove(test_file)
        os.remove(output_file)
    except:
        pass

if __name__ == "__main__":
    test_medium_compression()
