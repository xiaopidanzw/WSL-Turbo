// Read-only disk usage backend for du.py.
#include "ntfs.hpp"

static U64 ceilDiv(U64 n, U64 unit) { return n / unit + (n % unit != 0); }

static string human(U64 n) {
    if (n < 1024) return std::to_string(n);
    U64 unit = 1024;
    unsigned i = 1;
    while (n / unit >= 1024) { unit *= 1024; ++i; }
    U64 whole = ceilDiv(n, unit);
    const char suffix = " KMGTPE"[i];
    if (n / unit < 10) {
        U64 tenths = (n / unit) * 10 + ceilDiv((n % unit) * 10, unit);
        if (tenths < 100)
            return std::to_string(tenths / 10) + "." + std::to_string(tenths % 10) + suffix;
        return string("10") + suffix;
    }
    return std::to_string(whole) + suffix;
}

class Scanner {
    std::unordered_set<U64> seen;
    U64 block;
    size_t depth;
    bool all, links, nul;
    Reader reader;

    void error(const char* op, const wstring& label, DWORD code) {
        failed = true;
        const char* msg = code == ERROR_ACCESS_DENIED ? "Permission denied" :
                          code == ERROR_FILE_NOT_FOUND || code == ERROR_PATH_NOT_FOUND ?
                          "No such file or directory" : nullptr;
        string message = msg ? string(msg) : "Windows error " + std::to_string(code);
        fprintf(stderr, "du: %s '%s': %s\n", op, utf8(label).c_str(), message.c_str());
    }

    bool first(U64 id) { return links || seen.insert(id).second; }

public:
    bool failed = false;
    Scanner(U64 unit, size_t maxDepth, wstring flags, DWORD clusterBytes)
        : block(unit), depth(maxDepth), all(flags.find(L'a') != wstring::npos),
          links(flags.find(L'l') != wstring::npos), nul(flags.find(L'0') != wstring::npos),
          reader(clusterBytes) {}

    void print(U64 size, const wstring& label) {
        string value = block ? std::to_string(ceilDiv(size, block)) : human(size);
        if (fprintf(stdout, "%s\t%s%c", value.c_str(), utf8(label).c_str(), nul ? 0 : '\n') < 0)
            std::exit(1);
    }

    U64 scan(const wstring& path, const wstring& label, const wstring& kind) {
        Handle root(path, FILE_READ_ATTRIBUTES);
        BY_HANDLE_FILE_INFORMATION info;
        if (!root || !GetFileInformationByHandle(root.h, &info)) {
            error("cannot access", label, GetLastError());
            return 0;
        }
        if (!first((U64(info.nFileIndexHigh) << 32) | info.nFileIndexLow)) return 0;
        if (kind != L"dir") {
            U64 n = std::stoull(kind);
            print(n, label);
            return n;
        }
        // Iterative depth-first walk preserves hard-link attribution and postorder output.
        std::deque<Frame> stack;
        auto initial = reader.list(path);
        if (initial.err) error("cannot read directory", label, initial.err);
        stack.emplace_back(path, label, std::move(initial));
        for (;;) {
            auto& f = stack.back();
            if (f.next == f.entries.size()) {
                if (stack.size() - 1 <= depth) print(f.total, f.label);
                U64 n = f.total;
                stack.pop_back();
                if (stack.empty()) return n;
                stack.back().total += n;
                continue;
            }
            const Entry& e = f.entries[f.next++];
            if (e.err) { error("cannot access", join(f.label, L'/', linuxName(e.name)), e.err); continue; }
            if (e.dir) {
                auto items = reader.child(f);
                if (!first(e.id)) continue;
                auto child = join(f.path, L'\\', e.name);
                auto display = join(f.label, L'/', linuxName(e.name));
                if (items.err) error("cannot read directory", display, items.err);
                stack.emplace_back(std::move(child), std::move(display), std::move(items));
            } else {
                if (!first(e.id)) continue;
                f.total += e.bytes;
                if (all && stack.size() <= depth) print(e.bytes, join(f.label, L'/', linuxName(e.name)));
            }
        }
    }
};

int wmain(int argc, wchar_t** argv) try {
    // 125 means unsupported, before any output; the launcher will run the system du.
    if (argc < 8 || (argc - 5) % 3 || wcslen(argv[1]) != 1 || *argv[1] < 'A' || *argv[1] > 'Z')
        return 125;
    DWORD cluster = clusterSize(*argv[1]);
    if (!cluster) return 125;
    _setmode(_fileno(stdout), _O_BINARY);
    _setmode(_fileno(stderr), _O_BINARY);
    wstring flags = argv[4];
    Scanner scanner(std::stoull(argv[2]), std::stoull(argv[3]), flags, cluster);
    U64 sum = 0;
    for (int i = 5; i < argc; i += 3) {
        sum += scanner.scan(nativePath(*argv[1], argv[i]), argv[i + 1], argv[i + 2]);
    }
    if (flags.find(L'c') != wstring::npos) scanner.print(sum, L"total");
    return fflush(stdout) != 0 || scanner.failed;
} catch (const std::exception& e) {
    fprintf(stderr, "wsl-turbo: %s\n", e.what());
    return 1;
}
