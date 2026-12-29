// Read-only directory stream. Python owns all CLI semantics and presentation.
#include "ntfs.hpp"

static bool output(const void* data, size_t n) {
    return !n || fwrite(data, 1, n, stdout) == n;
}

template<class T>
static void append(string& target, T value) {
    target.append(reinterpret_cast<const char*>(&value), sizeof value);
}

// One length-prefixed batch per visited directory in preorder. Windows is
// little-endian. UTF-8 names are length-prefixed too (tabs/newlines are legal).
static bool emit(const Listing& list, bool details) {
    string payload;
    for (const auto& e : list.entries) {
        string name = utf8(linuxName(e.name));
        append(payload, DWORD(name.size()));
        append(payload, e.attributes);
        if (details) {
            append(payload, e.size);
            append(payload, e.modified);
            append(payload, e.bytes);
            append(payload, e.links);
            append(payload, e.err);
            append(payload, e.access);
        }
        payload += name;
    }
    if (payload.size() > MAXDWORD) throw std::runtime_error("directory is too large");
    DWORD header[] = {list.err, DWORD(payload.size())};
    return output(header, sizeof header) && output(payload.data(), payload.size());
}

int wmain(int argc, wchar_t** argv) try {
    // DRIVE RELATIVE_PATH DEPTH FLAGS [EXCLUDED_NAME ...]
    if (argc < 5 || wcslen(argv[1]) != 1) return 125;
    DWORD cluster = clusterSize(*argv[1]);
    if (!cluster) return 125;
    wstring path = nativePath(*argv[1], argv[2]);
    size_t depth = std::stoull(argv[3]);
    wstring flags = argv[4];
    Options opts;
    bool display = flags.find(L'p') != wstring::npos;
    bool details = display || flags.find(L's') != wstring::npos;
    opts.query = display ? Query::Display : details ? Query::Details : Query::Names;
    opts.hideDot = flags.find(L'h') != wstring::npos;
    opts.sortNames = flags.find(L't') != wstring::npos;
    for (int i = 5; i < argc; ++i) opts.skip.emplace_back(argv[i]);
    Reader reader(cluster, std::move(opts));
    _setmode(_fileno(stdout), _O_BINARY);
    setvbuf(stdout, nullptr, _IOFBF, 65536);
    if (!output("WT03", 4)) return 1;
    std::deque<Frame> stack;
    if (depth) stack.emplace_back(path, L"", reader.list(path));
    while (!stack.empty()) {
        auto& frame = stack.back();
        if (frame.next == 0 && !emit(frame, details)) return 1;
        if (stack.size() >= depth || frame.next == frame.entries.size()) {
            stack.pop_back();
            continue;
        }
        const auto& entry = frame.entries[frame.next++];
        if (!entry.dir) continue;
        auto items = reader.child(frame, depth - stack.size());
        stack.emplace_back(join(frame.path, L'\\', entry.name), L"", std::move(items));
    }
    return fflush(stdout) != 0;
} catch (const std::exception& e) {
    fprintf(stderr, "wsl-turbo: %s\n", e.what());
    return 1;
}
