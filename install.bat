@echo off
setlocal EnableDelayedExpansion
cd /d "%~dp0"
set "TARGET_COMP=%~1"
echo === HarnessAsApp install ===

if defined TARGET_COMP (
    echo [1/8] Checking whether %TARGET_COMP% from this venv is running...
    python scripts\check_running.py --venv-dir "%~dp0venv" --target "%TARGET_COMP%"
) else (
    echo [1/8] Checking whether any companion from this venv is running...
    python scripts\check_running.py --venv-dir "%~dp0venv"
)
if errorlevel 2 goto running_check_warn
if errorlevel 1 goto running_abort
goto running_check_done

:running_abort
echo.
echo   [ERROR] A companion app from this venv is currently running ^(see above^).
echo   [ERROR] Please close it ^(or stop the MCP host holding it^) and re-run install.bat.
echo   [ERROR] install.bat will not terminate running processes for you.
echo.
exit /b 1

:running_check_warn
echo.
echo   [WARN] Could not verify running processes ^(see above^). Continuing.
echo.

:running_check_done

echo [2/8] Cleaning up stale pip artifacts...
for %%F in ("venv\Scripts\*.deleteme") do (
    echo   Removing leftover executable: %%~nxF
    del /q "%%F"
)
for /d %%D in ("venv\Lib\site-packages\~*") do (
    echo   Removing stale pip remnant: %%~nxD
    rd /s /q "%%D"
    if exist "%%D" echo   [WARN] Could not remove %%~nxD ^(in use?^) -- ignoring
)

echo [3/8] Updating submodules ^(if any^)...
git rev-parse --git-dir >nul 2>&1
if errorlevel 1 (
    echo   [WARN] Not a git checkout or git unavailable; skipping submodule update.
) else (
    git submodule update --init --recursive
    if errorlevel 1 (
        echo   [WARN] git submodule update failed ^(network/proxy?^); continuing.
    )
)

if not exist "venv\Scripts\python.exe" (
    echo [4/8] Creating virtual environment ^(venv^)...
    python -m venv venv
    if errorlevel 1 goto venv_failed
) else (
    echo [4/8] Using existing virtual environment ^(venv^)
)
goto venv_ok

:venv_failed
echo.
echo   [ERROR] Failed to create virtual environment ^(python -m venv venv^).
echo   [ERROR] Ensure Python 3.11+ is on PATH.
echo.
exit /b 1

:venv_ok
(call )
call venv\Scripts\activate.bat
if errorlevel 1 (
    echo   [ERROR] Failed to activate venv\Scripts\activate.bat.
    exit /b 1
)

if defined TARGET_COMP (
    echo [5/8] Single-companion mode ^(%TARGET_COMP%^): skipping dev tools, refreshing comp-sdk...
    goto install_sdk
)
echo [5/8] Installing workspace dev tools and comp-sdk...
venv\Scripts\python.exe -m pip install --upgrade pip -q
if errorlevel 1 (
    echo   [WARN] Could not upgrade pip; continuing with current pip.
)
venv\Scripts\python.exe -m pip install -e ".[dev]"
if errorlevel 1 goto core_failed

:install_sdk
rem pip reads what comp-sdk declares (extras included) from its installed metadata, which is only written here.
if not exist "comp-sdk\pyproject.toml" (
    echo   [ERROR] comp-sdk\pyproject.toml not found.
    exit /b 1
)
venv\Scripts\python.exe -m pip install -e ".\comp-sdk"
if errorlevel 1 goto core_failed
if defined TARGET_COMP goto core_ok

echo   Installing optional native window backend ^(pywebview^)...
venv\Scripts\python.exe -m pip install -e ".[gui]"
if errorlevel 1 (
    echo   [WARN] pywebview could not be installed on this platform/Python version.
    echo   [WARN] Companion GUIs will still work via automatic system-browser fallback.
)
goto core_ok

:core_failed
echo.
echo   [ERROR] Failed to install core dependencies or comp-sdk.
echo   [ERROR] Environment is NOT ready -- check pip errors above.
echo.
exit /b 1

:core_ok

if defined TARGET_COMP (
    echo [6/8] Installing companion app %TARGET_COMP%...
    if not exist "%TARGET_COMP%\pyproject.toml" (
        echo   [ERROR] %TARGET_COMP%\pyproject.toml not found.
        exit /b 1
    )
    venv\Scripts\python.exe -m pip install -e ".\%TARGET_COMP%"
    if errorlevel 1 (
        echo   [ERROR] Failed to install companion app %TARGET_COMP%.
        exit /b 1
    )
) else (
    echo [6/8] Installing companion app folders ^(comp-^*^)...
    for /d %%C in ("comp-*") do (
        if /i not "%%~nxC"=="comp-sdk" (
            if exist "%%C\pyproject.toml" (
                echo   Installing %%~nxC...
                venv\Scripts\python.exe -m pip install -e ".\%%~nxC"
                if errorlevel 1 (
                    echo.
                    echo   [ERROR] Failed to install companion app %%~nxC.
                    exit /b 1
                )
            )
        )
    )
)

echo [7/8] Verifying environment integrity...
venv\Scripts\python.exe scripts\verify_env.py
if errorlevel 1 (
    echo.
    echo   [ERROR] Environment self-check failed ^(see above^).
    exit /b 1
)

echo [8/8] Checking the architecture rules (static)...
if defined TARGET_COMP (
    venv\Scripts\python.exe scripts\check_architecture.py --static --only "%TARGET_COMP%"
) else (
    venv\Scripts\python.exe scripts\check_architecture.py --static
)
if errorlevel 1 (
    echo.
    echo   [ERROR] Architecture rules are violated ^(see above^). The environment itself is ready.
    echo   [ERROR] Fix the implementation, not the rules: docs\architecture.md
    exit /b 1
)

echo.
echo === Done ===
echo   Run tests : venv\Scripts\python.exe -m pytest -q
echo   Check rules: venv\Scripts\python.exe scripts\check_architecture.py  ^(docs\architecture.md^)
echo   Run graph : venv\Scripts\python.exe -m comp_graph_app --open-on-start --workspace .
exit /b 0
