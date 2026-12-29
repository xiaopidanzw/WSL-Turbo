// Exercise the production traversal against in-memory backups. No disk I/O.
#include "../src/rm_tree.hpp"
#include <algorithm>
#include <cassert>
#include <iostream>
#include <vector>

using Id = std::uint64_t;
struct Cancel {};
struct Disk {
    std::map<Id, std::vector<RemoveEntry>> contents;
    std::vector<Id> erased;
    Id changed = 0, refused = 0, locked = 0;
};

struct Pin {
    Disk& disk;
    Id id;
    bool dir;

    Pin open(const RemoveEntry& entry) {
        if (entry.id == disk.refused) throw DeclineRemoval{};
        return {disk, entry.id, entry.dir};
    }
    template<class Visit>
    void list(Visit visit) {
        assert(dir);
        for (const auto& child : disk.contents.at(id)) visit(child);
    }
    void verify() {
        if (id == disk.changed) throw ChangedTree{};
    }
    void erase() {
        if (id == disk.locked) throw Cancel{};
        if (dir) {
            for (const auto& child : disk.contents.at(id))
                if (std::find(disk.erased.begin(), disk.erased.end(), child.id) == disk.erased.end())
                    throw Cancel{}; // a directory containing a new entry
        }
        disk.erased.push_back(id);
    }
};

using Tree = RemovalTree<Pin>;
const RemoveEntry root{L"backup", 10, true};

static Disk sample(int count = 129) {
    Disk disk;
    disk.contents[10] = {{L"one", 11, true}, {L"two", 12, true}};
    disk.contents[11] = {{L"empty", 13, true}};
    disk.contents[12] = {};
    disk.contents[13] = {};
    for (int i = 4; i < count; ++i)
        disk.contents[11 + i % 2].push_back({std::to_wstring(i), Id(10 + i), false});
    return disk;
}

template<class Error, class Action>
static void reject(Action action) {
    try {
        action();
        assert(false);
    } catch (const Error&) {}
}

int main() {
    const Disk source = sample();
    size_t scenarios = 0;
    for (int count : {128, 129, 6410, 32768}) {
        auto original = sample(count);
        auto backup = original;
        Pin parent{backup, 1, true};
        Tree tree;
        auto size = tree.prepare(parent, root);
        assert(size == size_t(count) && backup.erased.empty());
        size_t grants = 0;
        tree.execute([&](size_t done) {
            assert(done == grants * 32 && backup.erased.size() == done);
            ++grants;
        });
        assert(grants == (size + 31) / 32);
        assert(tree.removed == size && backup.erased.back() == root.id);
        assert(std::set<Id>(backup.erased.begin(), backup.erased.end()).size() == size);
        assert(original.erased.empty());
        reject<ChangedTree>([&] { tree.execute([](size_t) {}); });
        ++scenarios;
    }
    for (int which = 0; which < 4; ++which) {
        auto backup = sample(which == 0 ? 127 : which == 1 ? 32769 : 129);
        if (which == 2) backup.refused = 130;
        if (which == 3) {
            for (Id i = 13; i < 145; ++i) backup.contents[i] = {{L"d", i + 1, true}};
            backup.contents[11].resize(1);
            backup.contents[12].clear();
        }
        Pin parent{backup, 1, true};
        Tree tree;
        reject<DeclineRemoval>([&] { tree.prepare(parent, root); });
        reject<ChangedTree>([&] { tree.execute([](size_t) {}); });
        assert(backup.erased.empty());
        ++scenarios;
    }
    for (int which = 0; which < 7; ++which) {
        auto backup = source;
        Pin parent{backup, 1, true};
        Tree tree;
        if (which == 0) {
            backup.contents[11].push_back({L"duplicate-id", 12, false});
            reject<ChangedTree>([&] { tree.prepare(parent, root); });
        } else {
            tree.prepare(parent, root);
            auto& files = backup.contents[12];
            if (which == 1) files.front().name += L"x";
            if (which == 2) files.front().id += 1000;
            if (which == 3) files.front().dir = true;
            if (which == 4) files.pop_back();
            if (which == 5) files.push_back({L"late", 1000, false});
            if (which == 6) backup.changed = 17;
            reject<ChangedTree>([&] { tree.execute([](size_t) {}); });
        }
        assert(backup.erased.empty());
        ++scenarios;
    }
    for (size_t stop : {0, 32, 96, 128}) {
        auto backup = source;
        Pin parent{backup, 1, true};
        Tree tree;
        tree.prepare(parent, root);
        reject<Cancel>([&] {
            tree.execute([&](size_t done) {
                if (done == stop) throw Cancel{};
            });
        });
        assert(tree.removed == stop && backup.erased.size() == stop);
        assert(std::find(backup.erased.begin(), backup.erased.end(), root.id) == backup.erased.end());
        reject<ChangedTree>([&] { tree.execute([](size_t) { assert(false); }); });
        assert(tree.removed == stop && backup.erased.size() == stop);
        ++scenarios;
    }
    for (bool locked : {true, false}) {
        auto backup = source;
        Pin parent{backup, 1, true};
        Tree tree;
        tree.prepare(parent, root);
        if (locked) backup.locked = 12;
        reject<Cancel>([&] {
            tree.execute([&](size_t done) {
                if (!locked && done == 32) backup.contents[10].push_back({L"late", 1000, false});
            });
        });
        assert(tree.removed == backup.erased.size());
        assert(std::find(backup.erased.begin(), backup.erased.end(), root.id) == backup.erased.end());
        assert(std::find(backup.erased.begin(), backup.erased.end(), 1000) == backup.erased.end());
        reject<ChangedTree>([&] { tree.execute([](size_t) {}); });
        ++scenarios;
    }
    assert(source.erased.empty());
    std::cout << scenarios << " in-memory rm scenarios passed\n";
}
