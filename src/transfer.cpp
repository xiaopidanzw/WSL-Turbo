// New destinations only. All path components are opened relative to a pinned
// directory. Never use a pathname to remove a file or overwrite an existing one.
#include "ntpath.hpp"
#include <bcrypt.h>

static bool onlyData(HANDLE src) {
    alignas(FILE_STREAM_INFO) unsigned char buf[512];
    if (!GetFileInformationByHandleEx(src, FileStreamInfo, buf, sizeof buf)) {
        DWORD error = GetLastError();
        if (error == ERROR_MORE_DATA || error == ERROR_INSUFFICIENT_BUFFER) return false;
        throw Problem{error};
    }
    auto p = reinterpret_cast<FILE_STREAM_INFO*>(buf);
    return p->NextEntryOffset == 0 && p->StreamNameLength == 7 * sizeof(wchar_t) &&
           wstring_view(p->StreamName, 7) == L"::$DATA";
}

// Both batch moves and publication of completed copies are atomic NTFS
// renames of open handles. ReplaceIfExists always stays FALSE.
static void renameNew(HANDLE file, HANDLE parent, const wstring& name) {
    leaf(name);
    alignas(FILE_RENAME_INFORMATION) unsigned char buf[sizeof(FILE_RENAME_INFORMATION) + 512]{};
    auto info = reinterpret_cast<FILE_RENAME_INFORMATION*>(buf);
    info->RootDirectory = parent;
    info->FileNameLength = ULONG(name.size() * sizeof(wchar_t));
    memcpy(info->FileName, name.data(), info->FileNameLength);
    IO_STATUS_BLOCK io{};
    // NT requires at least the complete, padded structure even for "a".
    ULONG bytes = sizeof(FILE_RENAME_INFORMATION) + info->FileNameLength;
    NTSTATUS rc = NtSetInformationFile(file, &io, info, bytes, FileRenameInformation);
    if (rc < 0) throw Problem{RtlNtStatusToDosError(rc)};
}

struct Item {
    Handle source, destination;
    wstring target;
    size_t parent;
    U64 size;
    unsigned depth;
    bool dir, link, native;
    Info original;
    U64 outputId = 0;
    FILETIME outputWrite{};
    DWORD outputLinks = 0;
    DWORD outputAttributes = 0;
};

struct NoCase {
    bool operator()(const wstring& left, const wstring& right) const {
        int result = CompareStringOrdinal(left.data(), int(left.size()),
                                          right.data(), int(right.size()), TRUE);
        check(result != 0);
        return result == CSTR_LESS_THAN;
    }
};

#include "copytree.hpp"

struct Transfer {
    Handle source, destination;
    std::vector<Handle> ancestors;
    std::vector<Item> plan;
    TreeCopy folders{plan};
    bool move = false, tree = false, archive = false;
    U64 total = 0, nameBytes = 0;
    unsigned done = 0, sequence = 0;
    std::vector<unsigned char> buffer;

    void add(HANDLE dir, const wstring& name, wstring target, U64 ino, bool folder,
             size_t parent = top, unsigned depth = 0, bool link = false) {
        check(depth < 128 && plan.size() < maxEntries);
        running();
        leaf(target);
        nameBytes += target.size() * sizeof(wchar_t);
        check(nameBytes <= 8u << 20);
        ACCESS_MASK access = FILE_READ_ATTRIBUTES;
        // During the tree scan request metadata only. Opening thousands of
        // data streams before we even know which engine can copy them is
        // expensive on a cold drive. Reopen by pinned parent and verify the
        // same identity before the first actual read.
        if (folder) access |= FILE_LIST_DIRECTORY | FILE_TRAVERSE;
        else if (!tree) access |= move ? DELETE : FILE_READ_DATA;
        auto h = openOne(dir, name, access, folder ? shareDir : shareRead,
                         FILE_OPEN, link ? 0 : (folder ? FILE_DIRECTORY_FILE : FILE_NON_DIRECTORY_FILE));
        Info file(h.h, link);
        file.match(ino);
        check(link || file.dir() == folder);
        bool native = link || (file.raw.dwFileAttributes &
            (FILE_ATTRIBUTE_READONLY | FILE_ATTRIBUTE_SYSTEM | FILE_ATTRIBUTE_HIDDEN |
             FILE_ATTRIBUTE_SPARSE_FILE | FILE_ATTRIBUTE_COMPRESSED | FILE_ATTRIBUTE_TEMPORARY));
        U64 size = folder || link ? 0 : file.bytes();
        if (folder) {
            directory(h.h);
        } else if (!link) {
            native = native || file.raw.nNumberOfLinks != 1 || (!move && !onlyData(h.h));
            check(size <= std::numeric_limits<U64>::max() - total);
            total += size;
        }
        check(!native || (tree && parent != top));
        plan.push_back({std::move(h), {}, std::move(target), parent, size, depth,
                        folder, link, native, file});
    }

    void scan(size_t i) {
        alignas(8) unsigned char buf[64 * 1024];
        // Adding entries may reallocate plan. Keep the handle value, not an Item&.
        auto h = plan[i].source.h;
        auto depth = plan[i].depth;
        while (GetFileInformationByHandleEx(h, FileIdBothDirectoryInfo, buf, sizeof buf)) {
            auto entry = reinterpret_cast<FILE_ID_BOTH_DIR_INFO*>(buf);
            for (;;) {
                wstring name(entry->FileName, entry->FileNameLength / sizeof(wchar_t));
                if (name != L"." && name != L"..") {
                    check(!(entry->FileAttributes & (FILE_ATTRIBUTE_OFFLINE |
                            FILE_ATTRIBUTE_RECALL_ON_OPEN | FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS)));
                    bool link = entry->FileAttributes & FILE_ATTRIBUTE_REPARSE_POINT;
                    add(h, name, name, U64(entry->FileId.QuadPart) + 2,
                        !link && (entry->FileAttributes & FILE_ATTRIBUTE_DIRECTORY), i, depth + 1, link);
                }
                if (!entry->NextEntryOffset) break;
                entry = reinterpret_cast<FILE_ID_BOTH_DIR_INFO*>(
                    reinterpret_cast<unsigned char*>(entry) + entry->NextEntryOffset);
            }
        }
        auto error = GetLastError();
        check(error == ERROR_NO_MORE_FILES, error);
    }

    void prepare(Request& req) {
        auto version = req.next();
        auto mode = req.next();
        move = mode == "move";
        archive = mode == "archive" || mode == "archive-file";
        tree = mode == "tree" || mode == "archive";
        // Older helpers decline the new frames before doing any work.
        check((version == "WT5.3" && (move || mode == "copy")) ||
              (version == "WT6.0" && (tree || archive)));
        Volume origin(req), output(req);
        bool same = origin.path == output.path;
        // Only copies may cross drives. A second drive letter for the same
        // volume could disguise a recursive destination, so decline that too.
        check(same ? origin.serial == output.serial : (!move && origin.serial != output.serial));
        auto from = req.name(), to = req.name();
        auto fromID = req.number(), toID = req.number(), count = req.number();
        check(count <= 8192 && (!(tree || archive) || count == 1) && (!move || count >= 64));
        std::vector<U64> sourceIDs, destIDs;
        source = folder(origin.root.h, from, fromID, sourceIDs, ancestors);
        destination = folder(output.root.h, to, toID, destIDs, ancestors);
        std::set<wstring, NoCase> targets;
        std::set<U64> files;
        for (size_t i = 0; i < count; ++i) {
            auto name = req.name(), target = req.name();
            auto ino = req.number();
            check(count == 1 || name == target);
            check(files.insert(ino).second && targets.insert(target).second);
            if (tree && same)
                check(std::find(destIDs.begin(), destIDs.end(), ino - 2) == destIDs.end());
            add(source.h, name, std::move(target), ino, tree);
        }
        check(req.pos == req.data.size());
        if (tree) {
            for (size_t i = 0; i < plan.size(); ++i) if (plan[i].dir) scan(i);
            folders.partition(archive);
        }
        check(tree || move || plan.size() >= 64 || total >= minBytes);
        if (!move) {
            ULARGE_INTEGER available;
            win(GetDiskFreeSpaceExW(output.path.c_str(), &available, nullptr, nullptr));
            check(total <= available.QuadPart, ERROR_DISK_FULL);
            buffer.resize(1024 * 1024);
        }
    }

    // Test every final name again before asking the parent for permission.
    // A name appearing after Linux's checks must never trigger a native retry.
    void checkTargets() {
        for (auto& item : plan) {
            if (item.parent != top) continue;
            Handle prior;
            auto rc = openRelative(destination.h, item.target, FILE_READ_ATTRIBUTES, shareDir,
                                   FILE_OPEN, 0, prior);
            check(rc == missingName, rc >= 0 ? ERROR_FILE_EXISTS : RtlNtStatusToDosError(rc));
        }
    }

    Handle createOutput(HANDLE parent, const wstring& finalName) {
        const auto access = FILE_WRITE_DATA | FILE_READ_ATTRIBUTES | DELETE |
                            (archive ? FILE_WRITE_ATTRIBUTES : 0);
        constexpr auto options = FILE_NON_DIRECTORY_FILE | FILE_SEQUENTIAL_ONLY;
        // An entire tree has its own private staging directory. Creating its
        // leaves exclusively there avoids a second rename for every file.
        if (tree) return openOne(parent, finalName, access, 0, FILE_CREATE, options);
        for (int attempt = 0; attempt < 16; ++attempt) {
            wchar_t tmp[96];
            swprintf(tmp, 96, L".wsl-turbo-%lx-%llx-%x.tmp", GetCurrentProcessId(),
                     GetTickCount64(), ++sequence);
            if (_wcsicmp(tmp, finalName.c_str()) == 0) continue;
            Handle result;
            auto rc = openRelative(parent, tmp, access, 0, FILE_CREATE, options, result);
            if (rc == nameCollision) continue;
            if (rc < 0) throw Problem{RtlNtStatusToDosError(rc)};
            return result;
        }
        throw Problem{ERROR_FILE_EXISTS};
    }

    void copyFile(Item& item, HANDLE parent) {
        auto out = createOutput(parent, item.target);
        try {
            U64 remaining = item.size, since = 0;
            while (remaining) {
                running();
                auto want = DWORD(std::min<U64>(buffer.size(), remaining));
                DWORD n, written;
                win(ReadFile(item.source.h, buffer.data(), want, &n, nullptr));
                check(n > 0 && n <= want, ERROR_HANDLE_EOF);
                win(WriteFile(out.h, buffer.data(), n, &written, nullptr));
                check(written == n, ERROR_WRITE_FAULT);
                remaining -= n;
                since += n;
                if (since >= (32u << 20)) {
                    confirm("WT5 CONTINUE\n");
                    since = 0;
                }
            }
            Info completed(out.h);
            check(Info(item.source.h).bytes() == item.size && completed.bytes() == item.size);
            item.outputId = completed.id();
            if (item.size >= minBytes) confirm("WT5 CONTINUE\n");
            running();
            if (archive) setArchiveTimes(out.h, item.original);
            if (!tree) renameNew(out.h, parent, item.target);
        } catch (...) {
            // Only this attempt's exclusive FILE_CREATE handle is disposable.
            // No path-based cleanup, recursive removal or source deletion.
            FILE_DISPOSITION_INFO discard{TRUE};
            win(SetFileInformationByHandle(out.h, FileDispositionInfo, &discard, sizeof discard));
            throw;
        }
        if (tree) item.destination = std::move(out);
        else out.close();
    }

    void execute() {
        if (tree) {
            folders.createDirectories(destination.h);
            folders.runNative();
            folders.phase = "copy";
            done = folders.prepared;
        }
        for (auto& item : plan) {
            if (tree && (item.native || item.dir)) continue;
            running();
            if (done && done % 32 == 0) confirm("WT5 CONTINUE\n");
            HANDLE parent = item.parent == top ? destination.h : plan[item.parent].destination.h;
            if (move) {
                renameNew(item.source.h, parent, item.target);
            } else {
                if (tree) folders.acquireData(item);
                copyFile(item, parent);
            }
            ++done;
            if (!tree) item.source.close();
        }
        if (tree) folders.publish(destination.h);
    }
};

int wmain(int argc, wchar_t** argv) {
    if (argc != 2 || wcscmp(argv[1], L"--protocol-1") != 0) return 2;
    SetConsoleCtrlHandler(onBreak, TRUE);
    Transfer job;
    // No code below may offer SKIP after the read-only planning phase.
    bool preparing = true;
    DWORD code = ERROR_GEN_FAILURE;
    try {
        Request request;
        job.prepare(request);
        preparing = false;
        job.checkTargets();
        if (job.tree) job.folders.authorize();
        else confirm("WT5 READY\n");
        job.execute();
        sendBytes("WT5 DONE\n");
        return 0;
    } catch (const Problem& failure) {
        code = failure.code;
    } catch (...) {
        code = ERROR_NOT_ENOUGH_MEMORY;
    }
    if (job.tree && !preparing) job.folders.cancel();
    try {
        char line[128];
        bool skip = preparing && !interrupted && code != ERROR_CANCELLED &&
                    code != ERROR_DISK_FULL && code != ERROR_FILE_INVALID;
        if (!preparing && job.tree && string_view(job.folders.phase) != "preflight")
            snprintf(line, sizeof line, "WT6 ERROR %lu %s\n", code, job.folders.phase);
        else
            snprintf(line, sizeof line, "WT5 %s %lu %u\n", skip ? "SKIP" : "ERROR", code, job.done);
        sendBytes(line);
        return skip ? 125 : 1;
    } catch (...) {
        return 1;
    }
}
