/*
 * SPDX-License-Identifier: GPL-3.0-only
 *
 * Windows GUI single-file launcher for osu-rep-convert.
 * Extracts the embedded runtime ZIP into a private temporary directory, runs
 * pythonw.exe -I -B osu_replay_editor.pyw, and removes the temp directory on exit.
 */

#define _UNICODE
#include <windows.h>
#include <shellapi.h>
#include <stdbool.h>
#include <stdio.h>
#include <wchar.h>

static bool run_process(const wchar_t *file, wchar_t *command, const wchar_t *directory)
{
    STARTUPINFOW startup = { .cb = sizeof(startup) };
    PROCESS_INFORMATION process;
    DWORD exit_code = 1;

    if (!CreateProcessW(file, command, NULL, NULL, FALSE, CREATE_NO_WINDOW,
                        NULL, directory, &startup, &process))
        return false;

    CloseHandle(process.hThread);
    if (WaitForSingleObject(process.hProcess, INFINITE) == WAIT_OBJECT_0)
        GetExitCodeProcess(process.hProcess, &exit_code);
    CloseHandle(process.hProcess);
    return exit_code == 0;
}

static bool write_payload(const wchar_t *path)
{
    HRSRC resource = FindResourceW(NULL, MAKEINTRESOURCEW(101), MAKEINTRESOURCEW(10));
    if (!resource)
        return false;

    DWORD bytes = SizeofResource(NULL, resource);
    HGLOBAL loaded = LoadResource(NULL, resource);
    const void *payload = loaded ? LockResource(loaded) : NULL;
    if (!payload || bytes == 0)
        return false;

    HANDLE output = CreateFileW(path, GENERIC_WRITE, 0, NULL, CREATE_NEW,
                                FILE_ATTRIBUTE_NORMAL, NULL);
    if (output == INVALID_HANDLE_VALUE)
        return false;

    DWORD written = 0;
    bool success = WriteFile(output, payload, bytes, &written, NULL) && written == bytes;
    CloseHandle(output);
    return success;
}

static void remove_runtime(const wchar_t *parent, const wchar_t *directory)
{
    wchar_t target[MAX_PATH + 2] = {0};
    DWORD length = GetFullPathNameW(directory, MAX_PATH, target, NULL);
    size_t parent_length = wcslen(parent);
    if (length <= parent_length || length >= MAX_PATH ||
        _wcsnicmp(target, parent, parent_length) != 0 ||
        wcsncmp(target + parent_length, L"ORC", 3) != 0 ||
        wcschr(target + parent_length, L'\\') != NULL)
        return;

    DWORD attributes = GetFileAttributesW(target);
    if (attributes == INVALID_FILE_ATTRIBUTES || (attributes & FILE_ATTRIBUTE_REPARSE_POINT))
        return;

    SHFILEOPSTRUCTW operation = {
        .wFunc = FO_DELETE,
        .pFrom = target,
        .fFlags = FOF_NO_UI,
    };
    SHFileOperationW(&operation);
}

static const wchar_t *launch_editor(const wchar_t *directory)
{
    wchar_t archive[MAX_PATH + 20];
    wchar_t system_tar[MAX_PATH + 20];
    wchar_t path[MAX_PATH + 30];

    swprintf(archive, ARRAYSIZE(archive), L"%ls\\payload.zip", directory);
    if (!write_payload(archive))
        return L"Could not unpack the application payload.";

    UINT size = GetSystemDirectoryW(system_tar, MAX_PATH);
    if (!size || size >= MAX_PATH)
        return L"Could not locate the Windows system directory.";
    wcscat(system_tar, L"\\tar.exe");

    wchar_t extract[] = L"tar.exe -xf payload.zip";
    if (!run_process(system_tar, extract, directory))
        return L"Windows tar could not extract the application runtime.";
    DeleteFileW(archive);

    swprintf(path, ARRAYSIZE(path), L"%ls\\tcl\\tcl8.6", directory);
    if (!SetEnvironmentVariableW(L"TCL_LIBRARY", path))
        return L"Could not configure Tcl.";
    swprintf(path, ARRAYSIZE(path), L"%ls\\tcl\\tk8.6", directory);
    if (!SetEnvironmentVariableW(L"TK_LIBRARY", path))
        return L"Could not configure Tk.";

    swprintf(path, ARRAYSIZE(path), L"%ls\\pythonw.exe", directory);
    wchar_t command[32768];
    int count = swprintf(command, ARRAYSIZE(command),
                         L"pythonw.exe -I -B \"%ls\\osu_replay_editor.pyw\"", directory);
    int argc = 0;
    wchar_t **argv = CommandLineToArgvW(GetCommandLineW(), &argc);
    if (argv && argc > 1 && count >= 0) {
        wchar_t replay[32768];
        DWORD length = GetFullPathNameW(argv[1], ARRAYSIZE(replay), replay, NULL);
        if (!length || length >= ARRAYSIZE(replay) || wcschr(replay, L'"') ||
            replay[length - 1] == L'\\') {
            LocalFree(argv);
            return L"Could not open the supplied replay path.";
        }
        count = swprintf(command + count, ARRAYSIZE(command) - (size_t)count,
                         L" \"%ls\"", replay);
    }
    if (argv)
        LocalFree(argv);

    if (count < 0 || !run_process(path, command, NULL))
        return L"osu-rep-convert could not start or closed with an error.";
    return NULL;
}

int WINAPI wWinMain(HINSTANCE instance, HINSTANCE previous, PWSTR command, int show)
{
    (void)instance;
    (void)previous;
    (void)command;
    (void)show;

    wchar_t parent[MAX_PATH];
    wchar_t directory[MAX_PATH];
    DWORD length = GetTempPathW(MAX_PATH, parent);
    const wchar_t *error = L"Could not create a temporary directory for osu-rep-convert.";

    if (length > 0 && length < MAX_PATH &&
        GetTempFileNameW(parent, L"ORC", 0, directory) &&
        DeleteFileW(directory) && CreateDirectoryW(directory, NULL)) {
        error = launch_editor(directory);
        remove_runtime(parent, directory);
    }
    if (error)
        MessageBoxW(NULL, error, L"osu-rep-convert", MB_OK | MB_ICONERROR);
    return error ? 1 : 0;
}
