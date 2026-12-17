@echo off
rem Запуск прототипа EXPIM на Windows: двойной клик по этому файлу.
chcp 65001 >nul
cd /d "%~dp0"

set "PY="
where py >nul 2>nul && set "PY=py -3"
if not defined PY where python >nul 2>nul && set "PY=python"
if not defined PY (
  echo Не найден Python. Установите Python 3.12 или новее с https://www.python.org/downloads/
  echo и при установке отметьте "Add python.exe to PATH".
  pause
  exit /b 1
)

if not exist ".venv\Scripts\python.exe" (
  echo [1/3] Создаю виртуальное окружение .venv ...
  %PY% -m venv .venv || goto :error
)

echo [2/3] Ставлю зависимости ...
".venv\Scripts\python.exe" -m pip install --disable-pip-version-check --only-binary :all: -q -r requirements.txt || goto :error

echo [3/3] Запускаю сервер: http://127.0.0.1:8000  (остановить: Ctrl+C или закрыть окно)
if not defined EXPIM_NO_BROWSER start "" /min powershell -NoProfile -Command "Start-Sleep 3; Start-Process http://127.0.0.1:8000"
".venv\Scripts\python.exe" -m uvicorn app.main:app --host 127.0.0.1 --port 8000
goto :eof

:error
echo.
echo Что-то пошло не так. Текст ошибки выше. Нужен Python 3.12 или новее и доступ в интернет для установки пакетов.
pause
exit /b 1
