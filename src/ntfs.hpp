#pragma once
// Shared read-only NTFS enumeration. No Linux option parsing or rendering here.
#define _WIN32_WINNT 0x0a00
#define NTDDI_VERSION 0x0A00000E
#define NOMINMAX
#include <windows.h>
#include <fcntl.h>
#include <io.h>
#include <algorithm>
#include <atomic>
#include <bit>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <condition_variable>
#include <deque>
#include <future>
#include <mutex>
#include <thread>
#include <stdexcept>
#include <string>
#include <string_view>
#include <unordered_set>
#include <vector>

using std::wstring;
using std::string;
using U64 = std::uint64_t;

// Resolve at runtime so older Windows installations can fall back to the Linux tool.
static const auto byName = std::bit_cast<decltype(&GetFileInformationByName)>(
    GetProcAddress(GetModuleHandleW(L"kernelbase.dll"), "GetFileInformationByName"));

static string utf8(const wstring& s) {
    int len = WideCharToMultiByte(CP_UTF8, 0, s.c_str(), -1, nullptr, 0, nullptr, nullptr);
    if (!len) throw std::runtime_error("invalid filename");
    string result(len, 0);
    WideCharToMultiByte(CP_UTF8, 0, s.c_str(), -1, result.data(), len, nullptr, nullptr);
    result.pop_back();
    return result;
}

struct Handle {
    HANDLE h;
    Handle(const wstring& path, DWORD access)
        : h(CreateFileW(path.c_str(), access, FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE,
                        nullptr, OPEN_EXISTING, FILE_FLAG_BACKUP_SEMANTICS | FILE_FLAG_OPEN_REPARSE_POINT, nullptr)) {}
    Handle(const Handle&) = delete;
    ~Handle() { if (h != INVALID_HANDLE_VALUE) CloseHandle(h); }
    explicit operator bool() const { return h != INVALID_HANDLE_VALUE; }
};

static DWORD clusterSize(wchar_t drive) {
    if (drive < L'A' || drive > L'Z' || !byName) return 0;
    wstring volume = wstring(1, drive) + L":\\";
    wchar_t fs[64];
    DWORD sectors, bytes, avail, total;
    if (GetDriveTypeW(volume.c_str()) != DRIVE_FIXED ||
        !GetVolumeInformationW(volume.c_str(), nullptr, 0, nullptr, nullptr, nullptr, fs, 64) ||
        wcscmp(fs, L"NTFS") || !GetDiskFreeSpaceW(volume.c_str(), &sectors, &bytes, &avail, &total))
        return 0;
    return sectors * bytes;
}

static wstring nativePath(wchar_t drive, wstring rel) {
    std::replace(rel.begin(), rel.end(), L'/', L'\\');
    return L"\\\\?\\" + wstring(1, drive) + L":\\" + rel;
}

struct Entry {
    wstring name;
    U64 id, bytes;
    bool dir;
    DWORD err = 0;
    DWORD attributes = 0;
    U64 size = 0;
    U64 modified = 0;
    DWORD links = 1;
    DWORD access = 0;
    U64 changed = 0;
};

enum class Query { Allocation, Names, Details, Display, Monitor };

struct Options {
    Query query = Query::Allocation;
    size_t monitorBudget = 0;
    bool hideDot = false;
    bool sortNames = false;
    std::vector<wstring> skip;
    bool include(std::wstring_view name) const {
        if (name == L"." || name == L".." || (hideDot && name.starts_with(L'.'))) return false;
        return std::find(skip.begin(), skip.end(), name) == skip.end();
    }
};

// DrvFs encodes Windows-reserved characters in the private-use area. Keep
// native names for Windows paths and convert only at the Linux boundary.
static wstring linuxName(wstring name) {
    for (auto& c : name) {
        if ((c >= 0xf001 && c <= 0xf01f) ||
            (c >= 0xf020 && c <= 0xf07f && wcschr(L"\"*:<>?\\|", c - 0xf000)))
            c -= 0xf000;
    }
    return name;
}

struct Listing {
    std::vector<Entry> entries;
    DWORD err = 0;
    size_t ahead = 0;
    std::deque<std::future<Listing>> pending;
    Listing() = default;
    Listing(Listing&&) = default;
};

class Workers {
    std::mutex lock;
    std::condition_variable ready;
    std::deque<std::packaged_task<Listing()>> tasks;
    std::vector<std::thread> threads;
    bool done = false;
public:
    Workers() {
        try {
            auto count = std::clamp(std::thread::hardware_concurrency(), 2u, 6u);
            for (unsigned i = 0; i < count; ++i) threads.emplace_back([this] {
                for (;;) {
                    std::unique_lock guard(lock);
                    ready.wait(guard, [this] { return done || !tasks.empty(); });
                    if (done) return;
                    auto next = std::move(tasks.front());
                    tasks.pop_front();
                    guard.unlock();
                    next();
                }
            });
        } catch (...) {
            stop();
            throw;
        }
    }
    std::future<Listing> submit(std::packaged_task<Listing()> job, bool demand) {
        auto result = job.get_future();
        {
            std::lock_guard guard(lock);
            if (demand) tasks.push_front(std::move(job));
            else tasks.push_back(std::move(job));
        }
        ready.notify_one();
        return result;
    }
    ~Workers() { stop(); }
private:
    void stop() {
        {
            std::lock_guard guard(lock);
            done = true;
        }
        ready.notify_all();
        for (auto& t : threads) t.join();
    }
};

struct Frame : Listing {
    wstring path, label;
    size_t next = 0;
    U64 total = 0;
    Frame(wstring p, wstring l, Listing items) : Listing(std::move(items)), path(std::move(p)), label(std::move(l)) {}
    Frame(Frame&&) = default;
};

static wstring join(const wstring& base, wchar_t sep, const wstring& name) {
    return base.back() == sep ? base + name : base + sep + name;
}

class Reader {
    static constexpr DWORD bufSize = 64 * 1024;
    DWORD cluster;
    const Options opts;
    mutable std::atomic<size_t> visited{0};
    Workers workers;

    // Bound lookahead to three levels (8, 4, 2 subdirectories). Only the
    // consumer waits for futures, decides which hard links count, and prints.
    void prefetch(Listing& f, const wstring& path, size_t remaining, int level = 0) {
        size_t limit = 8u >> level;
        while (f.pending.size() < limit && f.ahead < f.entries.size()) {
            const auto& item = f.entries[f.ahead++];
            if (!item.dir || (opts.query == Query::Monitor &&
                (item.err || _wcsicmp(item.name.c_str(), L".git") == 0 ||
                 (item.attributes & (FILE_ATTRIBUTE_REPARSE_POINT | FILE_ATTRIBUTE_OFFLINE))))) continue;
            auto next = join(path, L'\\', item.name);
            auto job = [this, next = std::move(next), level, remaining] {
                auto items = list(next);
                if (level < 2 && remaining > 1) prefetch(items, next, remaining - 1, level + 1);
                return items;
            };
            f.pending.push_back(workers.submit(std::packaged_task<Listing()>(std::move(job)),
                                               level == 0 && f.pending.empty()));
        }
    }

public:
    explicit Reader(DWORD clusterBytes, Options options = {})
        : cluster(clusterBytes), opts(std::move(options)) {}

    Listing child(Frame& f, size_t remaining = SIZE_MAX) {
        prefetch(f, f.path, remaining);
        auto items = f.pending.front().get();
        f.pending.pop_front();
        return items;
    }

    // NTFS directory records can lag behind a file's current allocation. Refresh
    // regular files by name without opening their data or following reparse points.
    Listing list(const wstring& path) const {
        alignas(8) unsigned char buffer[bufSize];
        Listing out;
        Handle dir(path, FILE_LIST_DIRECTORY);
        if (!dir) { out.err = GetLastError(); return out; }
        wstring full = path;
        if (full.back() != L'\\') full += L'\\';
        const auto prefix = full.size();
        while (GetFileInformationByHandleEx(dir.h, FileIdBothDirectoryInfo, buffer, bufSize)) {
            auto p = reinterpret_cast<FILE_ID_BOTH_DIR_INFO*>(buffer);
            for (;;) {
                std::wstring_view name(p->FileName, p->FileNameLength / sizeof(wchar_t));
                if (opts.include(name)) {
                    // Bound every worker, including speculative reads of wide
                    // ignored directories. Only the Git monitor has a budget.
                    if (opts.query == Query::Monitor &&
                        visited.fetch_add(1, std::memory_order_relaxed) >= opts.monitorBudget) {
                        out.err = ERROR_BUFFER_OVERFLOW;
                        return out;
                    }
                    DWORD attr = p->FileAttributes;
                    bool reparse = attr & FILE_ATTRIBUTE_REPARSE_POINT;
                    bool folder = (attr & FILE_ATTRIBUTE_DIRECTORY) && !reparse;
                    U64 bytes = p->AllocationSize.QuadPart;
                    Entry e{wstring(name), U64(p->FileId.QuadPart), bytes, folder};
                    e.attributes = attr;
                    e.size = p->EndOfFile.QuadPart;
                    e.modified = p->LastWriteTime.QuadPart;
                    if (!reparse && (opts.query == Query::Details || opts.query == Query::Display ||
                                     opts.query == Query::Monitor ||
                                     (opts.query == Query::Allocation && !folder))) {
                        full.resize(prefix);
                        full += name;
                        auto refresh = [&](auto& info, FILE_INFO_BY_NAME_CLASS kind) {
                            if (byName(full.c_str(), kind, &info, sizeof info)) {
                                bytes = info.AllocationSize.QuadPart;
                                e.size = info.EndOfFile.QuadPart;
                                e.modified = info.LastWriteTime.QuadPart;
                                e.links = info.NumberOfLinks;
                                e.attributes = info.FileAttributes;
                            } else {
                                e.err = GetLastError();
                                bytes = 0;
                            }
                        };
                        if (opts.query == Query::Display || opts.query == Query::Monitor) {
                            FILE_STAT_LX_INFORMATION current{};
                            refresh(current, FileStatLxByNameInfo);
                            e.access = current.EffectiveAccess;
                            if (opts.query == Query::Monitor) {
                                e.changed = current.ChangeTime.QuadPart;
                                // A replacement between enumeration and lookup
                                // makes this snapshot unsuitable for Git.
                                if (U64(current.FileId.QuadPart) != e.id ||
                                    ((attr ^ e.attributes) & (FILE_ATTRIBUTE_DIRECTORY |
                                                             FILE_ATTRIBUTE_REPARSE_POINT)))
                                    e.err = ERROR_RETRY;
                            }
                        } else {
                            FILE_STAT_BASIC_INFORMATION current;
                            refresh(current, FileStatBasicByNameInfo);
                        }
                    }
                    // Resident NTFS data lives in the MFT. DrvFs reports zero blocks.
                    if (bytes < cluster || folder || (reparse && IsReparseTagNameSurrogate(p->EaSize)))
                        bytes = 0;
                    e.bytes = bytes;
                    out.entries.push_back(std::move(e));
                }
                if (!p->NextEntryOffset) break;
                p = reinterpret_cast<FILE_ID_BOTH_DIR_INFO*>(
                    reinterpret_cast<unsigned char*>(p) + p->NextEntryOffset);
            }
        }
        DWORD code = GetLastError();
        if (code != ERROR_NO_MORE_FILES) out.err = code;
        if (opts.sortNames) {
            // Only the relative order of directories matters to the stream reader.
            std::stable_sort(out.entries.begin(), out.entries.end(), [](const Entry& a, const Entry& b) {
                if (a.dir != b.dir) return a.dir;
                return a.dir && utf8(linuxName(a.name)) < utf8(linuxName(b.name));
            });
        }
        return out;
    }

};
