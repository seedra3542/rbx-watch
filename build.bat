@echo off
rem Builds dist\RbxHelper.exe (one self-contained file, no Python needed to run it).
cd /d "%~dp0"
python -m pip install -q -r requirements.txt pyinstaller || exit /b 1
python -m PyInstaller --noconfirm --clean --onefile --console --name RbxHelper ^
  --collect-submodules rich --collect-submodules prompt_toolkit ^
  main.py || exit /b 1
echo.
echo Built dist\RbxHelper.exe
