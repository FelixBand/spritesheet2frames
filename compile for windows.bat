rd /s /q build
rd /s /q dist
pyinstaller --windowed --onefile --icon=icon.ico -n "spritesheet2frames" "spritesheet2frames.py"
pause