@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo === Baixador de Midia (site) ===
if not exist venv (
  echo Primeira execucao: criando ambiente e instalando dependencias...
  py -3 -m venv venv || python -m venv venv
  if errorlevel 1 ( echo Python nao encontrado. Instale em python.org e marque "Add to PATH". & pause & exit /b 1 )
)
call venv\Scripts\activate
pip install -q -r requirements.txt
where ffmpeg >nul 2>nul || echo AVISO: FFmpeg nao encontrado - rode: winget install Gyan.FFmpeg
where deno >nul 2>nul || echo AVISO: Deno nao encontrado - para YouTube rode: winget install DenoLand.Deno
start "" cmd /c "timeout /t 3 >nul & start http://127.0.0.1:5000"
python server.py
pause
