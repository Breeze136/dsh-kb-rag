@echo off
rem dsh-kb-rag -- Codex one-click installer entry (double-click, or run from cmd)
rem Full options: scripts\install-codex.ps1 header. Common ones:
rem   install-codex.cmd                  just install
rem   install-codex.cmd -Force           force reinstall (needed after editing agents\codex templates)
rem   install-codex.cmd -Uninstall       uninstall (keeps the knowledge base)
rem   install-codex.cmd -DryRun          print the plan only
rem   install-codex.cmd -Unattended      unattended: no prompts, skip+record optional
rem                                       steps (MCP smoke / codex CLI / verify), models
rem                                       MUST be ready, exit 1 if a core step fails
rem   install-codex.cmd -Unattended -Models   unattended + pre-download both models
rem   install-codex.cmd -Doctor          read-only health check
rem   install-codex.cmd -VenvDir D:\kbpy explicit venv dir (default <DSH_HOME>\kb-rag\venv)
rem
rem NOTE: keep this file ASCII-only. A UTF-8 .cmd with Chinese in rem lines gets
rem mis-parsed by cmd.exe (it reads the file in the OEM codepage before `chcp`
rem takes effect), and the real exit code can be lost. Chinese help lives in the .ps1.
setlocal
chcp 65001 >nul
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\install-codex.ps1" %*
set "RC=%ERRORLEVEL%"
if not defined RC set "RC=1"
echo.
if not "%RC%"=="0" echo [exit code %RC%]
pause
endlocal & exit /b %RC%
