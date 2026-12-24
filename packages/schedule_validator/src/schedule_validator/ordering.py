"""Dependency order for the checklist: depth level first, then alphabetical."""

from __future__ import annotations

from collections.abc import Mapping, Set


def dependency_order(deps: Mapping[str, Set[str]]) -> list[str]:
    """Order nodes so every node follows its dependencies.

    Nodes are grouped by depth (0 = no dependencies, else 1 + deepest dependency) and sorted
    alphabetically within a level. Self-references and unknown dependencies are ignored.
    Raises ValueError on a cycle.
    """
    graph = {node: {d for d in parents if d != node and d in deps} for node, parents in deps.items()}

    # Kahn's algorithm to detect cycles.
    remaining = {node: set(parents) for node, parents in graph.items()}
    ready = [node for node, parents in remaining.items() if not parents]
    visited = 0
    while ready:
        node = ready.pop()
        visited += 1
        for other, parents in remaining.items():
            if node in parents:
                parents.discard(node)
                if not parents:
                    ready.append(other)
    if visited != len(graph):
        cyclic = sorted(node for node, parents in remaining.items() if parents)
        raise ValueError(f"Dependency cycle between tables: {cyclic}")

    depth: dict[str, int] = {}

    def level(node: str) -> int:
        if node not in depth:
            depth[node] = 0 if not graph[node] else 1 + max(level(p) for p in graph[node])
        return depth[node]

    return sorted(graph, key=lambda node: (level(node), node))


__all__ = ["dependency_order"]
