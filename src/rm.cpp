// Opt-in single-tree removal. The read-only probe cannot accept a commit.
#include "ntpath.hpp"
#include "rm_tree.hpp"

static_assert(FileDispositionInfoEx == 21 && FileCaseSensitiveInfo == 23,
              "Use Windows 11 compatible MinGW-w64 headers");

constexpr DWORD unsupportedAttributes =
    FILE_ATTRIBUTE_REPARSE_POINT | FILE_ATTRIBUTE_READONLY | FILE_ATTRIBUTE_SYSTEM |
    FILE_ATTRIBUTE_OFFLINE | FILE_ATTRIBUTE_ENCRYPTED | FILE_ATTRIBUTE_RECALL_ON_OPEN |
    FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS | FILE_ATTRIBUTE_DEVICE;

struct Pin {
    Handle handle;
    bool dir;
    U64 id;
    DWORD attributes = 0;
    FILETIME modified{};

    Pin open(const RemoveEntry& entry) const {
        running();
        // Do not share delete access: neither this name nor any pinned
        // ancestor may be renamed out of the requested tree.
        DWORD access = DELETE | FILE_READ_ATTRIBUTES;
        if (entry.dir) access |= FILE_LIST_DIRECTORY | FILE_TRAVERSE |
                                 FILE_ADD_FILE | FILE_ADD_SUBDIRECTORY;
        auto child = openOne(handle.h, entry.name, access, entry.dir ? shareDir : shareRead,
                             FILE_OPEN, entry.dir ? FILE_DIRECTORY_FILE : FILE_NON_DIRECTORY_FILE);
        Info info(child.h);
        check(info.id() == entry.id && info.dir() == entry.dir, ERROR_FILE_INVALID);
        if (info.raw.dwFileAttributes & unsupportedAttributes ||
            (!entry.dir && info.raw.nNumberOfLinks != 1)) throw DeclineRemoval{};
        if (entry.dir) directory(child.h);
        return {std::move(child), entry.dir, entry.id, info.raw.dwFileAttributes,
                info.raw.ftLastWriteTime};
    }

    template<class Visit>
    void list(Visit visit) const {
        alignas(8) unsigned char buffer[64 * 1024];
        auto mode = FileIdBothDirectoryRestartInfo;
        while (GetFileInformationByHandleEx(handle.h, mode, buffer, sizeof buffer)) {
            mode = FileIdBothDirectoryInfo;
            auto p = reinterpret_cast<FILE_ID_BOTH_DIR_INFO*>(buffer);
            for (;;) {
                running();
                wstring name(p->FileName, p->FileNameLength / sizeof(wchar_t));
                if (name != L"." && name != L"..") {
                    // WSL can create entries that the Windows handle-relative
                    // interface cannot represent. Before any grant this is a
                    // clean preflight refusal so Python can recheck and use
                    // GNU rm; after a grant it stops without retrying.
                    if (!leafAllowed(name)) throw DeclineRemoval{};
                    if (p->FileAttributes & unsupportedAttributes) throw DeclineRemoval{};
                    visit(RemoveEntry{std::move(name), U64(p->FileId.QuadPart),
                                      bool(p->FileAttributes & FILE_ATTRIBUTE_DIRECTORY)});
                }
                if (!p->NextEntryOffset) break;
                p = reinterpret_cast<FILE_ID_BOTH_DIR_INFO*>(
                    reinterpret_cast<unsigned char*>(p) + p->NextEntryOffset);
            }
        }
        auto error = GetLastError();
        check(error == ERROR_NO_MORE_FILES, error);
    }

    void verify(bool deleting = false) const {
        running();
        Info info(handle.h);
        // Deleting children normally changes the parent's timestamp.
        check(info.id() == id && info.raw.dwFileAttributes == attributes &&
              ((dir && deleting) || CompareFileTime(&modified, &info.raw.ftLastWriteTime) == 0) &&
              (dir || info.raw.nNumberOfLinks == 1), ERROR_FILE_INVALID);
    }

    void erase() {
        verify(true);
        // We never clear attributes, follow links or retry a failed unlink
        // by name. NTFS itself rejects a directory that is no longer empty.
        FILE_DISPOSITION_INFO_EX disposition{
            FILE_DISPOSITION_FLAG_DELETE | FILE_DISPOSITION_FLAG_POSIX_SEMANTICS};
        win(SetFileInformationByHandle(handle.h, FileDispositionInfoEx,
                                       &disposition, sizeof disposition));
        handle.close();
    }
};

int wmain(int argc, wchar_t** argv) {
    if (argc != 2) return 2;
    bool inspect = wcscmp(argv[1], L"--check-1") == 0;
    if (!inspect && wcscmp(argv[1], L"--remove-1") != 0) return 2;
    SetConsoleCtrlHandler(onBreak, TRUE);
    RemovalTree<Pin> tree;
    bool planning = true, skip = false;
    DWORD code = ERROR_GEN_FAILURE;
    try {
        Request req;
        check(req.next() == "WR1");
        Volume volume(req);
        auto path = req.name();
        auto parentIno = req.number();
        auto name = req.name();
        auto ino = req.number();
        check(req.pos == req.data.size() && ino > 2 && ino != parentIno);
        // A bad name in the request is malformed protocol data, not an
        // unsupported directory entry: never turn it into a SKIP/fallback.
        leaf(name);
        std::vector<Handle> ancestors;
        std::vector<U64> ids;
        Pin parent{folder(volume.root.h, path, parentIno, ids, ancestors), true, parentIno - 2};
        check(std::find(ids.begin(), ids.end(), ino - 2) == ids.end(), ERROR_FILE_INVALID);
        auto count = tree.prepare(parent, {name, ino - 2, true});
        planning = false;
        string details = std::to_string(ino) + " " + std::to_string(count) + "\n";
        if (inspect) {
            sendBytes("WR1 CHECK " + details);
            return 0;
        }
        tree.execute([&](size_t done) {
            if (done) confirm("WR1 CONTINUE " + std::to_string(done) + "\n");
            else confirm("WR1 READY " + details);
        });
        sendBytes("WR1 DONE " + std::to_string(tree.removed) + "\n");
        return 0;
    } catch (const DeclineRemoval&) {
        code = ERROR_NOT_SUPPORTED;
        skip = planning;
    } catch (const ChangedTree&) {
        code = ERROR_FILE_INVALID;
    } catch (const Problem& p) {
        code = p.code;
        // An ID mismatch, missing entry, cancellation or broken pipe is
        // never a clean refusal. Never retry an uncertain operation.
        skip = planning && (code == ERROR_ACCESS_DENIED || code == ERROR_SHARING_VIOLATION ||
                            code == ERROR_NOT_SUPPORTED);
    } catch (...) {
        code = ERROR_NOT_ENOUGH_MEMORY;
    }
    try {
        if (skip && !interrupted && !tree.removed) {
            sendBytes("WR1 SKIP " + std::to_string(code) + "\n");
            return 125;
        }
        sendBytes("WR1 ERROR " + std::to_string(code) + " " + std::to_string(tree.removed) + "\n");
    } catch (...) {}
    return 1;
}
