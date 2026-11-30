rm -rf build
rm -rf dist
pyinstaller --onefile --windowed --icon=icon.png -n "spritesheet2frames" "spritesheet2frames.py"