@echo off
setlocal
set "TWITCHTUNE_PROFILE_DIR=%LOCALAPPDATA%\TwitchTune-Widgets-Preview"
start "" "%~dp0TwitchTune.exe"
endlocal
