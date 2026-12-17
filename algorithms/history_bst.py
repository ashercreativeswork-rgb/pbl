"""Binary search tree for historical delivery record search by timestamp.

Why this structure fits this operation:
    Historical delivery records are keyed by ISO-8601 timestamp strings
    (e.g. ``"2026-12-04 09:30:00"``), whose lexicographical order matches
    chronological order. A Binary Search Tree (BST) provides O(log K) average
    exact-timestamp lookup and efficient pruned in-order range queries
    (``search_range(start, end)``) that return records sorted ascending by
    timestamp without scanning records outside ``[start, end]``.

    Deliveries arrive in time order, which is the WORST case for a plain BST
    (every insert goes right, so the tree becomes a linked list with O(K)
    height). This tree is therefore AVL self-balancing: after each insert it
    rotates nodes so the two subtrees of every node differ in height by at
    most 1, which keeps height <= ~1.44 log2(K) and makes insert/search
    O(log K) worst case, and range queries O(log K + R).

Owned by: Suhan (W2). Implements SIGNATURES.md §7.
Pure Python — no Flask, no SQLite imports.
"""

from __future__ import annotations


class _BSTNode:
    """Internal BST node keyed by ISO timestamp; stores a list for duplicates."""

    __slots__ = ("timestamp", "records", "left", "right", "height")

    def __init__(self, timestamp: str, record: dict) -> None:
        self.timestamp: str = timestamp
        # Storing a list on the node preserves all records sharing the same timestamp.
        self.records: list[dict] = [record]
        self.left: _BSTNode | None = None
        self.right: _BSTNode | None = None
        self.height: int = 1


def _h(node: "_BSTNode | None") -> int:
    return node.height if node is not None else 0


def _fix_height(node: _BSTNode) -> None:
    node.height = 1 + max(_h(node.left), _h(node.right))


def _rotate_right(y: _BSTNode) -> _BSTNode:
    x = y.left
    y.left = x.right
    x.right = y
    _fix_height(y)
    _fix_height(x)
    return x


def _rotate_left(x: _BSTNode) -> _BSTNode:
    y = x.right
    x.right = y.left
    y.left = x
    _fix_height(x)
    _fix_height(y)
    return y


def _rebalance(node: _BSTNode) -> _BSTNode:
    """Restore the AVL property at ``node`` with at most two rotations."""
    _fix_height(node)
    balance = _h(node.left) - _h(node.right)
    if balance > 1:                                   # left-heavy
        if _h(node.left.left) < _h(node.left.right):  # left-right case
            node.left = _rotate_left(node.left)
        return _rotate_right(node)
    if balance < -1:                                  # right-heavy
        if _h(node.right.right) < _h(node.right.left):  # right-left case
            node.right = _rotate_right(node.right)
        return _rotate_left(node)
    return node


class HistoryBST:
    """AVL-balanced BST keyed by ISO timestamp string (lexicographic == chronological).

    Self-balancing keeps the height O(log K) even though records are
    inserted in chronological (already sorted) order.
    """

    def __init__(self) -> None:
        """Initialize an empty BST."""
        self._root: _BSTNode | None = None
        self._count: int = 0

    def insert(self, timestamp: str, record: dict) -> None:
        """Insert ``(timestamp, record)`` in O(log K) worst-case time.

        Duplicate timestamps are appended to the matching node's record list so
        no historical record is overwritten. After insertion, nodes on the
        path back to the root are rebalanced with AVL rotations.
        Why BST: maintains chronological ordering dynamically for range scans.
        """
        # Walk down, remembering the path so we can rebalance bottom-up
        # without recursion.
        path: list[tuple[_BSTNode, str]] = []
        current = self._root
        while current is not None:
            if timestamp < current.timestamp:
                path.append((current, "L"))
                current = current.left
            elif timestamp > current.timestamp:
                path.append((current, "R"))
                current = current.right
            else:
                current.records.append(record)  # duplicate: no shape change
                self._count += 1
                return

        child = _BSTNode(timestamp, record)
        self._count += 1
        # Re-link and rebalance every ancestor, deepest first.
        while path:
            parent, side = path.pop()
            if side == "L":
                parent.left = child
            else:
                parent.right = child
            child = _rebalance(parent)
        self._root = child

    def height(self) -> int:
        """Tree height (0 when empty) — O(1); stays O(log K) thanks to AVL."""
        return _h(self._root)

    def search(self, timestamp: str) -> dict | None:
        """Return the record at ``timestamp``, or None if not found (O(log K) avg).

        When multiple records share ``timestamp``, returns the first inserted.
        Why BST: halves the search space per comparison on average without
        scanning unrelated timestamps.
        """
        current = self._root
        while current is not None:
            if timestamp < current.timestamp:
                current = current.left
            elif timestamp > current.timestamp:
                current = current.right
            else:
                return current.records[0]
        return None

    def search_range(self, start: str, end: str) -> list[dict]:
        """Return all records with ``start <= timestamp <= end``, sorted ascending.

        Bounds are inclusive. Returns ``[]`` if ``start > end`` or tree is empty.
        Why BST: pruned in-order traversal skips subtrees outside ``[start, end]``
        and naturally emits matching records in ascending timestamp order.
        """
        if self._root is None or start > end:
            return []

        results: list[dict] = []
        # Iterative bounded in-order traversal avoids RecursionError on skewed trees.
        stack: list[_BSTNode] = []
        current: _BSTNode | None = self._root

        while stack or current is not None:
            while current is not None:
                stack.append(current)
                # Only descend left if values < current.timestamp can still be >= start.
                if current.timestamp > start:
                    current = current.left
                else:
                    current = None

            node = stack.pop()
            if start <= node.timestamp <= end:
                results.extend(node.records)

            # Only descend right if values > node.timestamp can still be <= end.
            if node.timestamp < end:
                current = node.right

        return results

    def __len__(self) -> int:
        """Return total number of inserted historical records (O(1))."""
        return self._count
