@echo off
cd /d "%~dp0"
where pyw >NUL 2>&1 && (start "" pyw -3 legendas_pt.py %* & exit /b)
where pythonw >NUL 2>&1 && (start "" pythonw legendas_pt.py %* & exit /b)
where python >NUL 2>&1 && (python legendas_pt.py %* & exit /b)
echo Python nao encontrado. Instala-o em https://www.python.org/downloads/ e marca "Add python.exe to PATH".
pause
