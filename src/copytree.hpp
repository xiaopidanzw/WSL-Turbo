// Directory-only transaction for the transfer helper. No source or existing
// destination is ever deleted. Newly created output stays in a sibling until
// both engines finish, then the root handle is renamed without replacement.
#pragma once

static FILETIME drvFsTime(FILETIME value) {
    // The default WSL2 9P mount truncates utimensat to whole seconds.
    constexpr U64 second = 10000000;
    U64 ticks = (U64(value.dwHighDateTime) << 32) | value.dwLowDateTime;
    ticks -= ticks % second;
    return {DWORD(ticks), DWORD(ticks >> 32)};
}

static void setArchiveTimes(HANDLE out, const Info& src) {
    auto access = drvFsTime(src.raw.ftLastAccessTime);
    auto modified = drvFsTime(src.raw.ftLastWriteTime);
    win(SetFileTime(out, nullptr, &access, &modified));
}

static string utf8(wstring_view path) {
    int count = WideCharToMultiByte(CP_UTF8, WC_ERR_INVALID_CHARS, path.data(),
                                    int(path.size()), nullptr, 0, nullptr, nullptr);
    check(count > 0 && count < 4096);
    string bytes(count, 0);
    check(WideCharToMultiByte(CP_UTF8, WC_ERR_INVALID_CHARS, path.data(), int(path.size()),
                              bytes.data(), count, nullptr, nullptr) == count);
    return bytes;
}

static string stageName() {
    unsigned char entropy[16];
    check(BCryptGenRandom(nullptr, entropy, sizeof entropy, BCRYPT_USE_SYSTEM_PREFERRED_RNG) == 0);
    string name = ".wsl-turbo-";
    constexpr char hex[] = "0123456789abcdef";
    for (unsigned char c : entropy) {
        name.push_back(hex[c >> 4]);
        name.push_back(hex[c & 15]);
    }
    return name + ".partial";
}

struct TreeCopy {
    std::vector<Item>& items;
    // All item names are stable once the read-only scan is complete.
    std::vector<std::map<wstring_view, size_t>> children;
    string description;
    wstring stage;
    size_t tasks = 0, fastFiles = 0, nativeFiles = 0;
    unsigned prepared = 0;
    const char* phase = "preflight";
    bool archive = false, nativeStarted = false, releasing = false;
    explicit TreeCopy(std::vector<Item>& plan) : items(plan) {}

    string relative(size_t i) const {
        wstring name = items[i].target;
        for (size_t p = items[i].parent; p != 0; p = items[p].parent)
            name = items[p].target + L"/" + name;
        return utf8(name);
    }

    void partition(bool preserve) {
        archive = preserve;
        children.resize(items.size());
        // Each exceptional directory owns its subtree. A special file delegates
        // its immediate directory, except at the root where only the leaf goes
        // to GNU cp. Parents precede children in this breadth-first plan.
        for (size_t i = 1; i < items.size(); ++i) {
            auto& item = items[i];
            check(children[item.parent].emplace(item.target, i).second);
            if (item.native && !item.dir && item.parent != 0)
                items[item.parent].native = true;
        }

        string name = stageName();
        stage.assign(name.begin(), name.end());
        check(_wcsicmp(stage.c_str(), items[0].target.c_str()) != 0);
        description = name + '\0';
        U64 fastBytes = 0;
        size_t fastEntries = 1;
        for (size_t i = 1; i < items.size(); ++i) {
            auto& item = items[i];
            bool covered = items[item.parent].native;
            item.native |= covered;
            if (!item.native) {
                ++fastEntries;
                if (!item.dir) ++fastFiles;
                fastBytes += item.size;
                continue;
            }
            if (!item.dir) ++nativeFiles;
            if (!covered) ++tasks;
            // Even within a delegated subtree Linux checks each reparse point
            // is a symlink and later checks its exact target without following.
            if (!covered || item.link) {
                description += covered ? 's' : item.dir ? 'd' : item.link ? 'l' : 'f';
                description += relative(i) + '\0';
                description += std::to_string(item.original.id() + 2) + '\0';
                check(tasks <= 1024 && description.size() <= 96 * 1024);
            }
        }
        check(fastEntries >= 32 || fastBytes >= minBytes);
    }

    void authorize() const {
        confirm("WT6 PLAN " + std::to_string(fastFiles) + " " + std::to_string(nativeFiles) +
                " " + std::to_string(tasks) + " " + std::to_string(description.size()) + "\n",
                description);
    }

    void createDirectories(HANDLE parent) {
        phase = "mkdir";
        for (auto& item : items) {
            if (!item.dir || item.native) continue;
            running();
            if (prepared && prepared % 32 == 0) confirm("WT5 CONTINUE\n");
            bool root = item.parent == top;
            HANDLE dir = root ? parent : items[item.parent].destination.h;
            item.destination = openOne(dir, root ? stage : item.target,
                dirAccess | FILE_ADD_FILE | FILE_ADD_SUBDIRECTORY | FILE_LIST_DIRECTORY |
                DELETE | (archive ? FILE_WRITE_ATTRIBUTES : 0), shareDir, FILE_CREATE, FILE_DIRECTORY_FILE);
            directory(item.destination.h);
            item.outputId = Info(item.destination.h).id();
            ++prepared;
        }
    }

    void handshake(const char* phase) const {
        confirm(string("WT6 ") + phase + " " + std::to_string(items[0].outputId + 2) + "\n");
    }

    void openOutput(Item& item) const {
        auto parent = items[item.parent].destination.h;
        item.destination = openOne(parent, item.target,
            item.dir ? dirAccess | FILE_LIST_DIRECTORY :
                       FILE_READ_ATTRIBUTES | (item.link ? 0 : FILE_READ_DATA),
            item.dir ? shareDir : shareRead, FILE_OPEN,
            item.dir ? FILE_DIRECTORY_FILE : item.link ? 0 : FILE_NON_DIRECTORY_FILE);
    }

    void acquireData(Item& item) {
        auto opened = openOne(items[item.parent].source.h, item.target,
                              FILE_READ_ATTRIBUTES | FILE_READ_DATA, shareRead,
                              FILE_OPEN, FILE_NON_DIRECTORY_FILE | FILE_SEQUENTIAL_ONLY);
        Info actual(opened.h);
        check(actual.id() == item.original.id() && actual.bytes() == item.size &&
              actual.raw.nNumberOfLinks == item.original.raw.nNumberOfLinks &&
              actual.raw.dwFileAttributes == item.original.raw.dwFileAttributes &&
              CompareFileTime(&actual.raw.ftLastWriteTime, &item.original.raw.ftLastWriteTime) == 0 &&
              (item.native || onlyData(opened.h)), ERROR_FILE_INVALID);
        item.source = std::move(opened);
    }

    void runNative() {
        if (!tasks) return;
        phase = "native";
        for (auto& item : items) {
            running();
            if (item.native && !item.dir && !item.link) acquireData(item);
        }
        nativeStarted = true;
        handshake("NATIVE");
        std::map<U64, U64> linked, reverse;
        std::map<U64, DWORD> linkCounts;
        if (archive) {
            for (auto& item : items)
                if (item.native && !item.dir && !item.link) ++linkCounts[item.original.id()];
        }
        for (auto& item : items) {
            if (!item.native) continue;
            running();
            openOutput(item);
            Info out(item.destination.h, item.link);
            item.outputId = out.id();
            check(out.raw.dwVolumeSerialNumber != item.original.raw.dwVolumeSerialNumber ||
                  out.id() != item.original.id(), ERROR_FILE_INVALID);
            if (item.dir) {
                directory(item.destination.h);
            } else if (!item.link) {
                check(out.bytes() == item.size, ERROR_FILE_INVALID);
                if (archive) {
                    // All members of a hard-link set must arrive through the
                    // same invocation, even across two disjoint subtrees.
                    check(linked.emplace(item.original.id(), out.id()).first->second == out.id());
                    check(reverse.emplace(out.id(), item.original.id()).first->second == item.original.id());
                    check(out.raw.nNumberOfLinks == linkCounts.at(item.original.id()), ERROR_FILE_INVALID);
                } else {
                    check(out.raw.nNumberOfLinks == 1);
                }
            }
            ++prepared;
        }
    }

    void verifyDirectory(size_t index, bool output) const {
        // Detect unexpected additions and substitutions even if the directory
        // timestamp was restored or the total entry count stayed the same.
        alignas(8) unsigned char buf[64 * 1024];
        auto h = output ? items[index].destination.h : items[index].source.h;
        const auto& expected = children[index];
        size_t count = 0;
        auto mode = FileIdBothDirectoryRestartInfo;
        while (GetFileInformationByHandleEx(h, mode, buf, sizeof buf)) {
            mode = FileIdBothDirectoryInfo;
            auto entry = reinterpret_cast<FILE_ID_BOTH_DIR_INFO*>(buf);
            for (;;) {
                wstring_view name(entry->FileName, entry->FileNameLength / sizeof(wchar_t));
                if (name != L"." && name != L"..") {
                    auto pos = expected.find(name);
                    check(pos != expected.end(), ERROR_FILE_INVALID);
                    const auto& item = items[pos->second];
                    auto id = output ? item.outputId : item.original.id();
                    check(U64(entry->FileId.QuadPart) == id, ERROR_FILE_INVALID);
                    ++count;
                }
                if (!entry->NextEntryOffset) break;
                entry = reinterpret_cast<FILE_ID_BOTH_DIR_INFO*>(
                    reinterpret_cast<unsigned char*>(entry) + entry->NextEntryOffset);
            }
        }
        auto error = GetLastError();
        check(error == ERROR_NO_MORE_FILES, error);
        check(count == expected.size(), ERROR_FILE_INVALID);
    }

    void verify(bool retry) {
        phase = "verify";
        if (retry) {
            for (size_t i = 1; i < items.size(); ++i) {
                auto& item = items[i];
                openOutput(item);
                Info out(item.destination.h, item.link);
                check(out.id() == item.outputId && (item.dir || item.link || out.bytes() == item.size),
                      ERROR_FILE_INVALID);
                if (!item.dir) {
                    check(out.raw.nNumberOfLinks == item.outputLinks &&
                          out.raw.dwFileAttributes == item.outputAttributes &&
                          CompareFileTime(&out.raw.ftLastWriteTime, &item.outputWrite) == 0,
                          ERROR_FILE_INVALID);
                }
            }
        }
        for (size_t i = items.size(); i-- > 0;) {
            running();
            auto& item = items[i];
            auto now = Info(item.source.h, item.link);
            check(now.id() == item.original.id() &&
                  CompareFileTime(&now.raw.ftLastWriteTime, &item.original.raw.ftLastWriteTime) == 0 &&
                  now.raw.nNumberOfLinks == item.original.raw.nNumberOfLinks &&
                  now.raw.dwFileAttributes == item.original.raw.dwFileAttributes, ERROR_FILE_INVALID);
            if (!retry && !item.dir) {
                // A failed directory rename briefly leaves descendants
                // unlocked. Reject changes before retrying publication.
                auto out = Info(item.destination.h, item.link);
                item.outputWrite = out.raw.ftLastWriteTime;
                item.outputLinks = out.raw.nNumberOfLinks;
                item.outputAttributes = out.raw.dwFileAttributes;
            }
            if (item.dir) {
                verifyDirectory(i, false);
                verifyDirectory(i, true);
                // Restore timestamps after all children, including GNU's
                // implied parents, have been populated.
                if (archive && !item.native && !retry)
                    setArchiveTimes(item.destination.h, item.original);
            }
        }
    }

    void publish(HANDLE parent) {
        constexpr DWORD delays[] = {10, 25, 60, 150};
        for (unsigned attempt = 0;; ++attempt) {
            handshake("COMMIT");
            verify(attempt != 0);
            // NTFS requires descendant handles to close before renaming the
            // parent. Keep the root itself locked throughout publication.
            phase = "publish";
            releasing = true;
            for (size_t i = items.size(); i-- > 1;) items[i].destination.close();
            running();
            try {
                renameNew(items[0].destination.h, parent, items[0].target);
                return;
            } catch (const Problem& p) {
                // An external reader can transiently hold a child open. Only
                // retry this non-replacing rename, never a copy or a conflict.
                if (attempt >= std::size(delays) ||
                    (p.code != ERROR_ACCESS_DENIED && p.code != ERROR_SHARING_VIOLATION &&
                     p.code != ERROR_LOCK_VIOLATION)) throw;
                Handle prior;
                auto rc = openRelative(parent, items[0].target, FILE_READ_ATTRIBUTES, shareDir,
                                       FILE_OPEN, 0, prior);
                if (rc != missingName) throw;
                Sleep(delays[attempt]);
            }
        }
    }

    void cancel() noexcept {
        // We can remove our private Windows outputs by their original handles.
        // Never walk/delete a partially populated GNU subtree, an unrecognised
        // entry, or stale names after closing handles. Report remaining work.
        if (nativeStarted || releasing) return;
        for (size_t i = items.size(); i-- > 0;) {
            auto& out = items[i].destination;
            if (out.h == INVALID_HANDLE_VALUE) continue;
            FILE_DISPOSITION_INFO discard{TRUE};
            SetFileInformationByHandle(out.h, FileDispositionInfo, &discard, sizeof discard);
            CloseHandle(std::exchange(out.h, INVALID_HANDLE_VALUE));
        }
    }
};
