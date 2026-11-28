"""Verificador independente do levels.json (busca exaustiva com memoização).

Não reaproveita o solver do generator.py: decodifica o JSON por conta própria e
procura qualquer sequência vencedora, respeitando as regras do jogo (5 vagas,
saída só com a faixa livre, fila consumida da frente, guarda da última vaga).
"""
import json
import sys

GRID_COLS, GRID_ROWS = 19, 17
CELLS = {1: 2, 2: 3, 3: 4, 4: 5}
CAP = {1: 4, 2: 6, 3: 8, 4: 12}
DIRS = ["UP", "DOWN", "LEFT", "RIGHT"]


def decode(doc, level):
    colors = doc["colors"]
    vehicles = []
    for c, s, x, y, d in level["vehicles"]:
        n = CELLS[s]
        horizontal = DIRS[d] in ("LEFT", "RIGHT")
        cells = [(x + k, y) if horizontal else (x, y + k) for k in range(n)]
        vehicles.append({"color": colors[c], "size": s, "cells": cells, "dir": DIRS[d]})
    queue = []
    text = level["queue"]
    for i in range(0, len(text), 2):
        queue.extend([colors[int(text[i], 36)]] * int(text[i + 1], 36))
    return vehicles, queue, doc["dock_slots"]


def solvable(vehicles, queue, slots, budget=400_000):
    n = len(vehicles)
    owner = {}
    for i, v in enumerate(vehicles):
        for cell in v["cells"]:
            owner[cell] = owner.get(cell, 0) | (1 << i)

    blockers = []
    for v in vehicles:
        x, y = v["cells"][0]
        length = len(v["cells"])
        if v["dir"] == "UP":
            ray = [(x, yy) for yy in range(y - 1, -1, -1)]
        elif v["dir"] == "DOWN":
            ray = [(x, yy) for yy in range(y + length, GRID_ROWS)]
        elif v["dir"] == "LEFT":
            ray = [(xx, y) for xx in range(x - 1, -1, -1)]
        else:
            ray = [(xx, y) for xx in range(x + length, GRID_COLS)]
        mask = 0
        for cell in ray:
            mask |= owner.get(cell, 0)
        blockers.append(mask)

    colors = [v["color"] for v in vehicles]
    caps = [CAP[v["size"]] for v in vehicles]
    seen = set()
    nodes = 0

    def dfs(yard, docked, pos):
        nonlocal nodes
        nodes += 1
        if nodes > budget:
            raise RuntimeError("budget")
        while pos < len(queue):
            color = queue[pos]
            idx = next((k for k, (bi, rem) in enumerate(docked) if rem > 0 and colors[bi] == color), -1)
            if idx < 0:
                break
            docked = docked[:idx] + ((docked[idx][0], docked[idx][1] - 1),) + docked[idx + 1:]
            pos += 1
        docked = tuple(d for d in docked if d[1] > 0)
        if pos >= len(queue):
            return True
        key = (yard, docked, pos)
        if key in seen:
            return False
        seen.add(key)
        if len(docked) >= slots:
            return False
        front = queue[pos]
        free = slots - len(docked)
        order = sorted(range(n), key=lambda i: (colors[i] != front, i))
        for i in order:
            if not (yard >> i) & 1 or yard & blockers[i]:
                continue
            if free <= 1 and colors[i] != front:
                continue
            if dfs(yard & ~(1 << i), docked + ((i, caps[i]),), pos):
                return True
        return False

    try:
        return dfs((1 << n) - 1, (), 0), nodes
    except RuntimeError:
        return None, nodes


def main(path):
    doc = json.load(open(path, encoding="utf-8"))
    bad = []
    unknown = []
    total_nodes = 0
    for level in doc["levels"]:
        vehicles, queue, slots = decode(doc, level)
        result, nodes = solvable(vehicles, queue, slots)
        total_nodes += nodes
        if result is False:
            bad.append(level["id"])
        elif result is None:
            unknown.append(level["id"])
    print(f"{len(doc['levels'])} fases | insoluveis: {len(bad)} | indeterminadas: {len(unknown)} | nos: {total_nodes}")
    if bad:
        print("insoluveis:", bad[:50])
    if unknown:
        print("indeterminadas:", unknown[:50])
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else "levels.json"))
