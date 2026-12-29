#pragma once
// The plan owns one pin per object. Only the read-only scan can extend it.
// Deletion accepts no paths, and visits the original pins children first.
#include <cstddef>
#include <cstdint>
#include <deque>
#include <map>
#include <set>
#include <string>
#include <utility>

struct DeclineRemoval {};
struct ChangedTree {};

struct RemoveEntry {
    std::wstring name;
    std::uint64_t id;
    bool dir;
};

template<class Pin>
class RemovalTree {
    struct Item {
        Pin pin;
        unsigned depth;
        std::map<std::wstring, std::pair<std::uint64_t, bool>> children;
    };
    std::deque<Item> items;
    std::set<std::uint64_t> ids;
    size_t nameUnits = 0;
    bool prepared = false;

    void add(Pin& parent, const RemoveEntry& entry, unsigned depth) {
        if (depth >= 128 || items.size() >= 32768 ||
            (nameUnits += entry.name.size()) > 4 * 1024 * 1024) throw DeclineRemoval{};
        if (!entry.id || !ids.insert(entry.id).second) throw ChangedTree{};
        items.push_back({parent.open(entry), depth, {}});
    }

    void verify() {
        for (auto& item : items) {
            item.pin.verify();
            if (!item.pin.dir) continue;
            // Consume each expected name exactly once. A late arrival must
            // never become part of the deletion plan, even on a retry.
            item.pin.list([&](const RemoveEntry& entry) {
                auto it = item.children.find(entry.name);
                if (it == item.children.end() ||
                    it->second != std::pair{entry.id, entry.dir}) throw ChangedTree{};
                item.children.erase(it);
            });
            if (!item.children.empty()) throw ChangedTree{};
        }
    }

public:
    size_t removed = 0;

    size_t prepare(Pin& parent, const RemoveEntry& root) {
        if (!items.empty() || !root.dir) throw ChangedTree{};
        add(parent, root, 0);
        for (size_t i = 0; i < items.size(); ++i) {
            auto& item = items[i];
            if (!item.pin.dir) continue;
            item.pin.list([&](const RemoveEntry& entry) {
                if (!item.children.emplace(entry.name, std::pair{entry.id, entry.dir}).second)
                    throw ChangedTree{};
                add(item.pin, entry, item.depth + 1);
            });
        }
        if (items.size() < 128) throw DeclineRemoval{};
        prepared = true;
        return items.size();
    }

    template<class Confirm>
    void execute(Confirm confirm) {
        if (!std::exchange(prepared, false)) throw ChangedTree{};
        confirm(0);
        verify();
        for (auto i = items.size(); i > 0; --i) {
            if (removed && removed % 32 == 0) confirm(removed);
            auto& pin = items[i - 1].pin;
            pin.erase();
            ++removed;
        }
    }
};
