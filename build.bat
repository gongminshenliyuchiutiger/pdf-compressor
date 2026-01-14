@echo off
echo Building PDF Compression Tool...
pyinstaller --noconfirm --clean pdf-compressor.spec
echo Build Complete. Executable is in dist/pdf-compressor.exe
pause
