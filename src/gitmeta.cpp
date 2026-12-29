// Emit a bounded metadata snapshot for Git's fsmonitor hook. Never open
// file contents, follow a reparse point or descend into the index directory.
#include "ntfs.hpp"

template<class T>
static void append(string& out, T value) {
    out.append(reinterpret_cast<const char*>(&value), sizeof(value));
}

int wmain(int argc, wchar_t** argv) try {
    if (argc != 4 || wcslen(argv[1]) != 1) return 125;
    DWORD cluster = clusterSize(*argv[1]);
    if (!cluster) return 125;
    size_t budget = std::min<size_t>(250000, std::stoull(argv[3]));
    Options opts;
    opts.query = Query::Monitor;
    opts.monitorBudget = budget + 1; // Includes the root .git entry.
    Reader reader(cluster, std::move(opts));
    auto path = nativePath(*argv[1], argv[2]);
    auto root = reader.list(path);
    auto git = std::find_if(root.entries.begin(), root.entries.end(),
                            [](const Entry& e) { return e.name == L".git"; });
    if (root.err || git == root.entries.end() || !git->dir || git->err) return 125;
    root.entries.erase(git);

    // Collect everything before returning success. An incomplete snapshot
    // must never be interpreted as a list of unchanged paths.
    string out;
    std::deque<Frame> stack;
    stack.emplace_back(std::move(path), L"", std::move(root));
    while (!stack.empty()) {
        auto& f = stack.back();
        if (f.err || stack.size() > 512) return 125;
        if (f.next == f.entries.size()) {
            stack.pop_back();
            continue;
        }
        const Entry& e = f.entries[f.next++];
        if (e.err || !e.id || !e.changed || _wcsicmp(e.name.c_str(), L".git") == 0 ||
            (e.attributes & (FILE_ATTRIBUTE_REPARSE_POINT | FILE_ATTRIBUTE_OFFLINE)) ||
            linuxName(e.name) != e.name) return 125;
        auto label = f.label.empty() ? e.name : join(f.label, L'/', e.name);
        auto name = utf8(label);
        if (name.empty() || name.size() >= 4096) return 125;
        append(out, DWORD(name.size()));
        append(out, e.attributes);
        append(out, e.id);
        append(out, e.size);
        append(out, e.modified);
        append(out, e.changed);
        append(out, e.links);
        append(out, e.access);
        out += name;
        if (out.size() > 32u * 1024 * 1024) return 125;
        if (e.dir) {
            auto child = reader.child(f);
            stack.emplace_back(join(f.path, L'\\', e.name), std::move(label), std::move(child));
        }
    }
    _setmode(_fileno(stdout), _O_BINARY);
    DWORD bytes = DWORD(out.size());
    return fwrite("WGM2", 1, 4, stdout) != 4 ||
           fwrite(&bytes, 1, 4, stdout) != 4 ||
           fwrite(out.data(), 1, out.size(), stdout) != out.size() || fflush(stdout) != 0;
} catch (const std::exception&) {
    return 125;
}
