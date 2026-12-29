#pragma once
// Pinned, handle-relative NTFS paths and bounded WSL request framing for
// the write helpers. No operation on a path is authorized by this layer.
#define _WIN32_WINNT 0x0a00
#define NTDDI_VERSION 0x0A00000E
#define NOMINMAX
#include <windows.h>
#include <winternl.h>
#include <algorithm>
#include <charconv>
#include <cstdint>
#include <cstdio>
#include <limits>
#include <map>
#include <set>
#include <string>
#include <string_view>
#include <utility>
#include <vector>

using std::string;
using std::string_view;
using std::wstring;
using std::wstring_view;
using U64 = std::uint64_t;
constexpr DWORD shareRead = FILE_SHARE_READ;
constexpr DWORD shareDir = FILE_SHARE_READ | FILE_SHARE_WRITE;
constexpr DWORD dirAccess = FILE_READ_ATTRIBUTES | FILE_TRAVERSE;
constexpr DWORD invalid = ERROR_INVALID_DATA;
constexpr size_t maxEntries = 32768, top = SIZE_MAX;
constexpr U64 minBytes = 16u << 20;
constexpr NTSTATUS missingName = NTSTATUS(0xc0000034);
constexpr NTSTATUS nameCollision = NTSTATUS(0xc0000035);

struct Problem { DWORD code; };
static void check(bool condition, DWORD code = invalid) {
    if (!condition) throw Problem{code};
}
static void win(BOOL ok) {
    if (!ok) throw Problem{GetLastError()};
}

struct Handle {
    HANDLE h = INVALID_HANDLE_VALUE;
    Handle() = default;
    explicit Handle(HANDLE value) : h(value) {}
    Handle(Handle&& other) noexcept : h(std::exchange(other.h, INVALID_HANDLE_VALUE)) {}
    Handle& operator=(Handle&& other) noexcept {
        std::swap(h, other.h);
        return *this;
    }
    Handle(const Handle&) = delete;
    ~Handle() { if (h != INVALID_HANDLE_VALUE) CloseHandle(h); }
    void close() { win(CloseHandle(std::exchange(h, INVALID_HANDLE_VALUE))); }
};

static volatile LONG interrupted;
static BOOL WINAPI onBreak(DWORD event) {
    if (event != CTRL_BREAK_EVENT && event != CTRL_C_EVENT) return FALSE;
    InterlockedExchange(&interrupted, 1);
    return TRUE;
}

static void sendBytes(string_view data) {
    while (!data.empty()) {
        DWORD written;
        win(WriteFile(GetStdHandle(STD_OUTPUT_HANDLE), data.data(), DWORD(data.size()),
                      &written, nullptr));
        check(written != 0, ERROR_BROKEN_PIPE);
        data.remove_prefix(written);
    }
}

static void receive(void* dest, DWORD size) {
    auto p = static_cast<char*>(dest);
    while (size) {
        DWORD n;
        win(ReadFile(GetStdHandle(STD_INPUT_HANDLE), p, size, &n, nullptr));
        check(n != 0, ERROR_BROKEN_PIPE);
        size -= n;
        p += n;
    }
}

static void running() {
    check(!interrupted, ERROR_CANCELLED);
}

static void confirm(string_view line, string_view data = {}) {
    running();
    sendBytes(line);
    sendBytes(data);
    char answer;
    receive(&answer, 1);
    check(answer == 'G', ERROR_CANCELLED);
    running();
}

struct Request {
    string data;
    size_t pos = 0;
    Request() {
        DWORD n;
        receive(&n, sizeof n);
        check(n > 0 && n <= 4u << 20);
        data.resize(n);
        receive(data.data(), n);
    }
    string_view next() {
        size_t end = data.find('\0', pos);
        check(end != string::npos);
        auto result = string_view(data).substr(pos, end - pos);
        pos = end + 1;
        return result;
    }
    U64 number() {
        auto s = next();
        U64 val = 0;
        auto end = s.data() + s.size();
        auto [p, ec] = std::from_chars(s.data(), end, val);
        check(ec == std::errc{} && p == end && val);
        return val;
    }
    wstring name() {
        auto s = next();
        if (s.empty()) return {};
        check(s.size() <= 32768);
        int n = MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, s.data(), int(s.size()), nullptr, 0);
        check(n > 0);
        wstring result(n, 0);
        check(MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, s.data(), int(s.size()),
                                  result.data(), n) == n);
        return result;
    }
};

// One unambiguous component must reject DrvFs-escaped punctuation, device
// names, DOS trimming and unpaired UTF-16 surrogates. Callers that may see
// names created by WSL can test this before treating an open failure as a
// clean preflight refusal; protocol-derived names still throw invalid data.
static bool leafAllowed(wstring_view s) {
    if (s.empty() || s.size() > 255 || s.back() == L'.' || s.back() == L' ') return false;
    for (size_t i = 0; i < s.size(); ++i) {
        wchar_t c = s[i];
        if (c < 32 || wcschr(L"\\/:*?\"<>|", c) || (c >= 0xf000 && c <= 0xf0ff))
            return false;
        if (c >= 0xd800 && c <= 0xdbff) {
            if (++i >= s.size() || s[i] < 0xdc00 || s[i] > 0xdfff) return false;
        } else if (c >= 0xdc00 && c <= 0xdfff) return false;
    }
    auto part = s.substr(0, s.find(L'.'));
    while (!part.empty() && part.back() == L' ') part.remove_suffix(1);
    auto equals = [](wstring_view a, const wchar_t* b) {
        return CompareStringOrdinal(a.data(), int(a.size()), b, -1, TRUE) == CSTR_EQUAL;
    };
    for (auto word : {L"CON", L"NUL", L"AUX", L"PRN", L"CONIN$", L"CONOUT$"})
        if (equals(part, word)) return false;
    if (part.size() == 4 && (equals(part.substr(0, 3), L"COM") || equals(part.substr(0, 3), L"LPT")))
        if (wcschr(L"0123456789\u00b9\u00b2\u00b3", part.back())) return false;
    return true;
}

static void leaf(wstring_view s) {
    check(leafAllowed(s));
}

// Use the NT handle-relative interface to avoid following a substituted
// junction or re-resolving any ancestor between checking and writing.
static NTSTATUS openRelative(HANDLE parent, wstring_view s, ACCESS_MASK access, DWORD share,
                             DWORD disposition, DWORD options, Handle& out) {
    leaf(s);
    UNICODE_STRING name;
    name.Length = name.MaximumLength = USHORT(s.size() * sizeof(wchar_t));
    name.Buffer = const_cast<wchar_t*>(s.data());
    OBJECT_ATTRIBUTES attrs;
    InitializeObjectAttributes(&attrs, &name, OBJ_CASE_INSENSITIVE | OBJ_DONT_REPARSE,
                               parent, nullptr);
    IO_STATUS_BLOCK io{};
    HANDLE h;
    NTSTATUS rc = NtCreateFile(&h, access | SYNCHRONIZE, &attrs, &io, nullptr,
                               FILE_ATTRIBUTE_NORMAL, share, disposition,
                               options | FILE_SYNCHRONOUS_IO_NONALERT | FILE_OPEN_REPARSE_POINT,
                               nullptr, 0);
    if (rc >= 0) {
        out = Handle(h);
        check(disposition != FILE_CREATE || io.Information == FILE_CREATED);
    }
    return rc;
}

static Handle openOne(HANDLE parent, wstring_view name, ACCESS_MASK access, DWORD share,
                      DWORD disposition, DWORD options) {
    Handle result;
    auto rc = openRelative(parent, name, access, share, disposition, options, result);
    if (rc < 0) throw Problem{RtlNtStatusToDosError(rc)};
    return result;
}

struct Info {
    BY_HANDLE_FILE_INFORMATION raw{};
    explicit Info(HANDLE handle, bool link = false) {
        win(GetFileInformationByHandle(handle, &raw));
        check(!(raw.dwFileAttributes & (FILE_ATTRIBUTE_OFFLINE | FILE_ATTRIBUTE_ENCRYPTED |
                                        FILE_ATTRIBUTE_RECALL_ON_OPEN | FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS)));
        check(bool(raw.dwFileAttributes & FILE_ATTRIBUTE_REPARSE_POINT) == link);
        if (link) {
            // Only a symlink, never a junction or cloud placeholder. The Linux
            // parent must independently see S_IFLNK before it can accept it.
            FILE_ATTRIBUTE_TAG_INFO tag{};
            win(GetFileInformationByHandleEx(handle, FileAttributeTagInfo, &tag, sizeof tag));
            check(tag.ReparseTag == IO_REPARSE_TAG_SYMLINK || tag.ReparseTag == 0xA000001DUL);
        }
    }
    U64 id() const { return (U64(raw.nFileIndexHigh) << 32) | raw.nFileIndexLow; }
    U64 bytes() const { return (U64(raw.nFileSizeHigh) << 32) | raw.nFileSizeLow; }
    bool dir() const { return raw.dwFileAttributes & FILE_ATTRIBUTE_DIRECTORY; }
    // On 64-bit WSL, the Linux 9P QID2INO macro adds 2 to the DrvFs file ID.
    void match(U64 ino) const { check(id() != 0 && id() + 2 == ino, ERROR_FILE_INVALID); }
};

static void directory(HANDLE h) {
    check(Info(h).dir());
    FILE_CASE_SENSITIVE_INFO mode{};
    win(GetFileInformationByHandleEx(h, FileCaseSensitiveInfo, &mode, sizeof mode));
    check(mode.Flags == 0);
}

struct Volume {
    wstring path;
    DWORD serial = 0;
    Handle root;

    explicit Volume(Request& req) {
        auto drive = req.next();
        check(drive.size() == 1 && drive[0] >= 'A' && drive[0] <= 'Z');
        path = wstring(1, wchar_t(drive[0])) + L":\\";
        wchar_t fs[64];
        check(GetDriveTypeW(path.c_str()) == DRIVE_FIXED);
        win(GetVolumeInformationW(path.c_str(), nullptr, 0, &serial, nullptr, nullptr, fs, 64));
        check(wcscmp(fs, L"NTFS") == 0);
        root = Handle(CreateFileW((L"\\\\?\\" + path).c_str(), dirAccess, shareDir, nullptr,
                                  OPEN_EXISTING, FILE_FLAG_BACKUP_SEMANTICS |
                                  FILE_FLAG_OPEN_REPARSE_POINT, nullptr));
        directory(root.h);
        // Verify this mount's inode convention before comparing any operands.
        check(Info(root.h).id() + 2 == req.number());
    }
};

static Handle folder(HANDLE root, wstring_view path, U64 ino, std::vector<U64>& ancestry,
                     std::vector<Handle>& pinned) {
    ancestry.push_back(Info(root).id());
    HANDLE current = root;
    Handle result;
    while (!path.empty()) {
        size_t sep = path.find(L'/');
        auto part = path.substr(0, sep);
        auto next = openOne(current, part, dirAccess, shareDir, FILE_OPEN, FILE_DIRECTORY_FILE);
        if (current != root) pinned.push_back(std::move(result));
        result = std::move(next);
        current = result.h;
        directory(current);
        ancestry.push_back(Info(current).id());
        if (sep == wstring_view::npos) break;
        path.remove_prefix(sep + 1);
        check(!path.empty());
    }
    Info(current).match(ino);
    if (current == root) {
        HANDLE copy;
        win(DuplicateHandle(GetCurrentProcess(), root, GetCurrentProcess(), &copy, 0, FALSE,
                            DUPLICATE_SAME_ACCESS));
        return Handle(copy);
    }
    return result;
}
