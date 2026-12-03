#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <shellapi.h>
#include <stdio.h>
#include <wchar.h>

typedef int (__cdecl *PythonMain)(int, wchar_t **);

static int startup_error(void) {
    MessageBoxW(NULL, L"Extract the complete TwitchTune archive, then start TwitchTune.exe again.",
                L"TwitchTune", MB_OK | MB_ICONERROR);
    return 1;
}

int WINAPI wWinMain(HINSTANCE instance, HINSTANCE previous, PWSTR command, int show) {
    wchar_t executable[32768], path[32768], entry[32768];
    const DWORD length = GetModuleFileNameW(NULL, executable, ARRAYSIZE(executable));
    if (!length || length == ARRAYSIZE(executable)) return startup_error();
    wchar_t *separator = wcsrchr(executable, L'\\');
    if (!separator) return startup_error();
    const int directory_length = (int)(separator - executable);
    if (swprintf(path, ARRAYSIZE(path), L"%.*ls\\_internal\\runtime\\python314.dll", directory_length, executable) < 0 ||
        swprintf(entry, ARRAYSIZE(entry), L"%.*ls\\_internal\\portable_entry.py", directory_length, executable) < 0 ||
        GetFileAttributesW(entry) == INVALID_FILE_ATTRIBUTES) return startup_error();

    HMODULE python = LoadLibraryExW(path, NULL, LOAD_LIBRARY_SEARCH_DLL_LOAD_DIR | LOAD_LIBRARY_SEARCH_DEFAULT_DIRS);
    if (!python) return startup_error();
    PythonMain run = (PythonMain)GetProcAddress(python, "Py_Main");
    if (!run) return startup_error();

    int count;
    wchar_t **args = CommandLineToArgvW(GetCommandLineW(), &count);
    if (!args || count < 1) return startup_error();
    wchar_t **python_args = LocalAlloc(LPTR, (count + 4) * sizeof(*python_args));
    if (!python_args) return startup_error();
    python_args[0] = executable;
    python_args[1] = L"-X";
    python_args[2] = L"utf8";
    python_args[3] = entry;
    for (int i = 1; i < count; ++i) python_args[i + 3] = args[i];
    int result = run(count + 3, python_args);
    LocalFree(python_args);
    LocalFree(args);
    return result;
}
