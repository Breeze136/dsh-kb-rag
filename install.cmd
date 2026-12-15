@echo off
rem dsh-kb-rag - one-click installer entry (double-click, or run from cmd)
rem Full options: see scripts\install.ps1 header. Examples:
rem   install.cmd                          just install (auto profile, deps into venv)
rem   install.cmd -Profile web -Models    pick profile + pre-download models
rem   install.cmd -Unattended              unattended: no prompts, skip+record optional
rem                                        steps, models MUST be ready (exit 1 if not)
rem   install.cmd -Unattended -DryRun      plan only (writes nothing, not even a log)
rem   install.cmd -DryRun                  print the plan only (writes nothing)
rem
rem All arguments are forwarded verbatim (%*), and the exit code is forwarded too,
rem so an outer installer / CI can tell success from failure.
rem
rem NOTE: keep this file ASCII-only. A UTF-8 .cmd with Chinese in rem lines gets
rem mis-parsed by cmd.exe (it reads the file in the OEM codepage before `chcp`
rem takes effect, and multibyte trail bytes can break line splitting) - the
rem observed symptom was a rem tail executed as a command and ERRORLEVEL ending
rem up empty, so the real exit code was lost. Chinese help lives in the .ps1.
setlocal
chcp 65001 >nul
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\install.ps1" %*
rem #67 exit code must be forwarded: without it a failed install still exits 0
rem and CI / double-click users / outer installers cannot tell success from failure.
set "RC=%ERRORLEVEL%"
if not defined RC set "RC=1"
echo.
if not "%RC%"=="0" echo [exit code %RC%]
pause
endlocal & exit /b %RC%
