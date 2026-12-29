// Windows peer for the isolated rm tests. It never accepts a path, deletes
// anything, or replaces an existing name. No dependency on the rm backend.
#define _WIN32_WINNT 0x0a00
#include <windows.h>
#include <winternl.h>
#include <cstdio>
#include <cstring>
#include <string>
#include <string_view>

using std::wstring_view;
constexpr DWORD shared = FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE;
constexpr DWORD flags = FILE_FLAG_BACKUP_SEMANTICS | FILE_FLAG_OPEN_REPARSE_POINT;

struct Error { DWORD code; };

static void require(bool ok) {
    if (!ok) throw Error{ERROR_INVALID_DATA};
}

struct Entry {
    HANDLE h;
    BY_HANDLE_FILE_INFORMATION info{};
    Entry(const wchar_t* path, bool dir, DWORD access = FILE_READ_ATTRIBUTES, DWORD share = shared)
        : h(CreateFileW(path, access, share, nullptr, OPEN_EXISTING, flags, nullptr)) {
        if (h == INVALID_HANDLE_VALUE) throw Error{GetLastError()};
        if (!GetFileInformationByHandle(h, &info) ||
            (info.dwFileAttributes & FILE_ATTRIBUTE_REPARSE_POINT) ||
            bool(info.dwFileAttributes & FILE_ATTRIBUTE_DIRECTORY) != dir ||
            (!dir && info.nNumberOfLinks != 1)) {
            CloseHandle(h);
            throw Error{ERROR_INVALID_DATA};
        }
    }
    Entry(const Entry&) = delete;
    ~Entry() { CloseHandle(h); }

    std::wstring path() const {
        wchar_t buf[32768];
        DWORD n = GetFinalPathNameByHandleW(h, buf, 32768, FILE_NAME_NORMALIZED);
        require(n && n < 32768);
        return {buf, n};
    }
};

static void reply(const std::string& line) {
    DWORD sent;
    require(WriteFile(GetStdHandle(STD_OUTPUT_HANDLE), line.data(), DWORD(line.size()),
                      &sent, nullptr) && sent == line.size());
}

// A collision must fail the test. Do not use a rename with replacement.
static void move(HANDLE source, HANDLE parent, wstring_view name) {
    alignas(FILE_RENAME_INFORMATION) unsigned char buf[sizeof(FILE_RENAME_INFORMATION) + 64]{};
    auto info = reinterpret_cast<FILE_RENAME_INFORMATION*>(buf);
    info->RootDirectory = parent;
    info->FileNameLength = ULONG(name.size() * sizeof(wchar_t));
    require(info->FileNameLength <= 64);
    std::memcpy(info->FileName, name.data(), info->FileNameLength);
    IO_STATUS_BLOCK io{};
    NTSTATUS status = NtSetInformationFile(source, &io, info,
        sizeof(FILE_RENAME_INFORMATION) + info->FileNameLength, FileRenameInformation);
    if (status < 0) throw Error{RtlNtStatusToDosError(status)};
}

static int run(wstring_view mode) {
    bool hold = mode == L"--hold-file" || mode == L"--hold-dir";
    require(hold || mode == L"--rename-file" || mode == L"--rename-dir");
    bool dir = mode == L"--hold-dir" || mode == L"--rename-dir";

    wchar_t cwd[32768];
    DWORD length = GetCurrentDirectoryW(32768, cwd);
    require(length && length < 32768);
    wstring_view path(cwd, length);
    auto name = path.substr(path.rfind(L'\\') + 1);
    require(name.size() == 24 && name.starts_with(L"rm-case-") &&
            name.find_first_not_of(L"0123456789abcdef", 8) == wstring_view::npos);
    Entry root(cwd, true, GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_WRITE);
    Entry marker(L".rm-test-only", false, GENERIC_READ, FILE_SHARE_READ);
    auto base = root.path();
    require(base.ends_with(L"\\" + std::wstring(name)) && marker.path() == base + L"\\.rm-test-only");
    char contents[25];
    DWORD bytes;
    require(!marker.info.nFileSizeHigh && marker.info.nFileSizeLow == name.size() &&
            ReadFile(marker.h, contents, sizeof contents, &bytes, nullptr) && bytes == name.size() &&
            std::string_view(contents, bytes) == std::string(name.begin(), name.end()));

    // Share DELETE during validation and close the child before trying to rename its directory.
    Entry tree(L"tree", true, FILE_READ_ATTRIBUTES | FILE_TRAVERSE);
    Entry branch(L"tree\\branch", true, FILE_READ_ATTRIBUTES | FILE_TRAVERSE);
    // The unlocked control moves the file first. The directory probe must
    // work even when pinned.bin has already become moved.bin.
    auto expected = dir ? branch.info : Entry(L"tree\\branch\\pinned.bin", false).info;
    try {
        auto operand = dir ? L"tree\\branch" : L"tree\\branch\\pinned.bin";
        Entry target(operand, dir,
                     hold ? GENERIC_READ : DELETE | FILE_READ_ATTRIBUTES,
                     hold ? FILE_SHARE_READ | FILE_SHARE_WRITE : shared);
        require(target.info.dwVolumeSerialNumber == expected.dwVolumeSerialNumber &&
                target.info.nFileIndexHigh == expected.nFileIndexHigh &&
                target.info.nFileIndexLow == expected.nFileIndexLow);
        // Recheck the open objects to catch a substituted parent during the probe.
        require(tree.path() == base + L"\\tree" && branch.path() == base + L"\\tree\\branch" &&
                target.path() == base + L"\\" + operand);
        if (hold) {
            reply("READY\n");
            for (int c; (c = std::getchar()) != EOF && c != '\n';) {}
        } else {
            move(target.h, dir ? tree.h : branch.h, dir ? L"moved-dir" : L"moved.bin");
            reply("MOVED\n");
        }
    } catch (Error error) {
        if (hold || (error.code != ERROR_SHARING_VIOLATION && error.code != ERROR_ACCESS_DENIED)) throw;
        reply("BLOCKED " + std::to_string(error.code) + "\n");
    }
    return 0;
}

int wmain(int argc, wchar_t** argv) {
    if (argc != 2) return 2;
    try {
        return run(argv[1]);
    } catch (Error error) {
        std::fprintf(stderr, "rm peer error %lu\n", error.code);
        return 1;
    }
}
