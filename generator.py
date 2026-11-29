#!/usr/bin/env python3
"""Gerador determinístico de fases do PetBusJam.

As fases geradas são sempre solucionáveis segundo as regras reais do jogo
(Godot 4, ``scripts/MainSceneBuilder.gd``):

* pátio de 14x9 células; veículos ocupam 2, 3 ou 4 células;
* um veículo só sai quando a faixa à frente dele está livre;
* o dock tem 5 vagas e o veículo fica preso a ela até embarcar todos;
* a fila é consumida da frente, um ursinho por vez.

O layout é montado de trás para frente: cada veículo só é posicionado se a
saída dele já estiver livre dos veículos posicionados antes. A ordem inversa
de posicionamento é, portanto, uma ordem de saída válida. As cores entram em
blocos contíguos ao longo dessa ordem, com a capacidade exata de cada bloco,
o que impede a fila de travar.

A mesma fase (mesmo id) é sempre idêntica, então dá para acrescentar fases
novas sem invalidar as que já foram publicadas.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import random
import sys
from pathlib import Path

# --- Regras do jogo (espelham MainSceneBuilder.gd / LevelGenerator.gd) -----
GRID_COLS = 19
GRID_ROWS = 17
VEHICLE_CELLS = {1: 2, 2: 3, 3: 4, 4: 5}
VEHICLE_CAPACITY = {1: 4, 2: 6, 3: 8, 4: 12}
DOCK_SLOTS = 4
COLORS = ("red", "blue", "yellow", "green", "purple", "brown", "pink", "cyan", "orange")
DIRS = ("UP", "DOWN", "LEFT", "RIGHT")

FORMAT_VERSION = 2
DEFAULT_TOTAL = 50
DEFAULT_OUTPUT = "levels.json"

# Curva de dificuldade: ursinhos por fase e cores liberadas.
START_BEARS = 22
BEARS_PER_LEVEL = 4
START_COLORS = 2
COLORS_EVERY = 7
MAX_COLORS = len(COLORS)

# Aglomeração dos veículos (0 = espalhado, 1 = empilhado).
DENSITY_BASE = 0.3
DENSITY_GAIN = 0.5
DENSITY_RAMP = 49.0

# Ursinhos que cada veículo na doca recebe por rodada.
QUEUE_BURST = 3

# Ursinhos misteriosos (aparecem como "?").
MYSTERY_FROM_LEVEL = 60
MYSTERY_EVERY = 500

LOCK_NAME = "levels.lock.json"


# --------------------------------------------------------------- utilidades ---

def _seed(level_id: int) -> int:
    """Semente estável entre execuções, máquinas e versões do Python."""
    digest = hashlib.blake2b(f"petbusjam/level/{level_id}".encode(), digest_size=8).digest()
    return int.from_bytes(digest, "big")


def _all_candidates() -> tuple:
    """Todas as posições válidas do pátio para cada tamanho e direção."""
    out = []
    for size, cells in VEHICLE_CELLS.items():
        for direction in DIRS:
            horizontal = direction in ("LEFT", "RIGHT")
            max_x = GRID_COLS - (cells if horizontal else 1)
            max_y = GRID_ROWS - (1 if horizontal else cells)
            for y in range(max_y + 1):
                for x in range(max_x + 1):
                    out.append((size, x, y, direction))
    return tuple(out)


CANDIDATES = _all_candidates()


class _Board:
    """Ocupação do pátio em bitboards (uma máscara por linha e por coluna)."""

    __slots__ = ("rows", "cols", "cells")

    def __init__(self) -> None:
        self.rows = [0] * GRID_ROWS
        self.cols = [0] * GRID_COLS
        self.cells = 0

    def fits(self, size: int, x: int, y: int, direction: str) -> bool:
        span = (1 << VEHICLE_CELLS[size]) - 1
        if direction in ("LEFT", "RIGHT"):
            return not self.rows[y] & (span << x)
        return not self.cols[x] & (span << y)

    def ray_clear(self, size: int, x: int, y: int, direction: str) -> bool:
        length = VEHICLE_CELLS[size]
        if direction == "UP":
            return not self.cols[x] & ((1 << y) - 1)
        if direction == "DOWN":
            return not self.cols[x] >> (y + length)
        if direction == "LEFT":
            return not self.rows[y] & ((1 << x) - 1)
        return not self.rows[y] >> (x + length)

    def place(self, size: int, x: int, y: int, direction: str) -> None:
        length = VEHICLE_CELLS[size]
        span = (1 << length) - 1
        if direction in ("LEFT", "RIGHT"):
            self.rows[y] |= span << x
            for k in range(length):
                self.cols[x + k] |= 1 << y
        else:
            self.cols[x] |= span << y
            for k in range(length):
                self.rows[y + k] |= 1 << x
        self.cells += length

    def contact(self, size: int, x: int, y: int, direction: str) -> int:
        """Quantas células vizinhas já estão ocupadas (aglomeração)."""
        length = VEHICLE_CELLS[size]
        horizontal = direction in ("LEFT", "RIGHT")
        own = {(x + k, y) if horizontal else (x, y + k) for k in range(length)}
        score = 0
        for cx, cy in own:
            for nx, ny in ((cx + 1, cy), (cx - 1, cy), (cx, cy + 1), (cx, cy - 1)):
                if (nx, ny) in own:
                    continue
                if 0 <= nx < GRID_COLS and 0 <= ny < GRID_ROWS and (self.rows[ny] >> nx) & 1:
                    score += 1
        return score


# ---------------------------------------------------------------- dificuldade ---

def level_profile(level_id: int) -> tuple[int, int, float]:
    """Devolve (ursinhos, cores, viés de aglomeração) para a fase.

    A fase 1 começa com 22 ursinhos e cada fase acrescenta 4. As cores são
    liberadas a cada 7 fases, de 2 até 9.
    """
    t = level_id - 1
    bears = START_BEARS + t * BEARS_PER_LEVEL
    colors = min(MAX_COLORS, START_COLORS + t // COLORS_EVERY)
    # Fases iniciais espalham os veículos (pátio arejado); as finais aglomeram
    # para criar correntes de bloqueio mais longas.
    density = DENSITY_BASE + DENSITY_GAIN * min(1.0, t / DENSITY_RAMP)
    return bears, colors, density


def _sizes_for_bears(rng: random.Random, bears: int) -> list:
    """Escolhe tamanhos de veículo cuja capacidade soma exatamente `bears`."""
    sizes: list = []
    remaining = bears
    while remaining > 0:
        options = [
            size
            for size, capacity in VEHICLE_CAPACITY.items()
            if capacity <= remaining and (remaining - capacity == 0 or remaining - capacity >= 4)
        ]
        if not options:
            options = [size for size, capacity in VEHICLE_CAPACITY.items() if capacity <= remaining]
        if not options:
            break
        size = rng.choice(options)
        sizes.append(size)
        remaining -= VEHICLE_CAPACITY[size]
    return sizes


def difficulty_label(bears: int) -> str:
    if bears <= 50:
        return "easy"
    if bears <= 100:
        return "medium"
    if bears <= 160:
        return "hard"
    return "expert"


# -------------------------------------------------------------------- layout ---

def _vehicle_cells(size: int, x: int, y: int, direction: str) -> tuple:
    length = VEHICLE_CELLS[size]
    if direction in ("LEFT", "RIGHT"):
        return tuple((x + k, y) for k in range(length))
    return tuple((x, y + k) for k in range(length))


def _ray_cells(size: int, x: int, y: int, direction: str) -> tuple:
    """Células à frente do veículo, na ordem em que ele sairia."""
    length = VEHICLE_CELLS[size]
    if direction == "UP":
        return tuple((x, yy) for yy in range(y - 1, -1, -1))
    if direction == "DOWN":
        return tuple((x, yy) for yy in range(y + length, GRID_ROWS))
    if direction == "LEFT":
        return tuple((xx, y) for xx in range(x - 1, -1, -1))
    return tuple((xx, y) for xx in range(x + length, GRID_COLS))


# Geometria pré-computada: um candidato só deixa de ser válido se outra peça
# ocupar uma das células dele ou uma das células da faixa à frente dele.
CELLS_OF = tuple(_vehicle_cells(*c) for c in CANDIDATES)
RAYS_OF = tuple(_ray_cells(*c) for c in CANDIDATES)


def _build_index() -> tuple:
    cells: dict = {}
    rays: dict = {}
    for i in range(len(CANDIDATES)):
        for cell in CELLS_OF[i]:
            cells.setdefault(cell, []).append(i)
        for cell in RAYS_OF[i]:
            rays.setdefault(cell, []).append(i)
    return cells, rays


CELL_INDEX, RAY_INDEX = _build_index()


def _place(rng: random.Random, sizes: list, density: float) -> list:
    """Uma tentativa de layout com o viés de aglomeração informado."""
    board = _Board()
    placed: list = []
    ray_owners: dict = {}  # célula -> veículos cuja faixa de saída passa por ela

    # Candidatos ainda válidos por tamanho, com remoção O(1) por troca.
    valid = {
        size: [ci for ci in range(len(CANDIDATES)) if CANDIDATES[ci][0] == size]
        for size in VEHICLE_CELLS
    }
    position = {size: {ci: i for i, ci in enumerate(valid[size])} for size in valid}

    def drop(ci: int) -> None:
        size = CANDIDATES[ci][0]
        i = position[size].pop(ci)
        last = valid[size].pop()
        if last != ci:
            valid[size][i] = last
            position[size][last] = i

    def score(ci: int) -> int:
        size, x, y, direction = CANDIDATES[ci]
        hit: set = set()
        for cell in CELLS_OF[ci]:
            hit |= ray_owners.get(cell, set())
        return len(hit) * 10 + board.contact(size, x, y, direction)

    for size in sizes:
        pool = valid[size]
        if not pool:
            break
        sample = rng.sample(pool, min(10, len(pool)))
        pick = max(sample, key=score) if rng.random() < density else min(sample, key=score)

        board.place(*CANDIDATES[pick])
        for cell in RAYS_OF[pick]:
            ray_owners.setdefault(cell, set()).add(len(placed))
        placed.append(CANDIDATES[pick])

        # Só os candidatos que tocam a peça nova podem ter ficado inválidos:
        # os que têm uma célula ocupada por ela (fits) e os que têm essa
        # célula dentro da própria faixa de saída (ray_clear).
        affected: set = set()
        for cell in CELLS_OF[pick]:
            affected.update(CELL_INDEX.get(cell, ()))
            affected.update(RAY_INDEX.get(cell, ()))
        for ci in affected:
            size_of = CANDIDATES[ci][0]
            if ci in position[size_of] and not (
                board.fits(*CANDIDATES[ci]) and board.ray_clear(*CANDIDATES[ci])
            ):
                drop(ci)

    return placed


def _build_layout(rng: random.Random, sizes: list, density: float) -> list:
    """Posiciona os veículos de trás para frente, garantindo saída viável.

    O viés `density` escolhe entre espalhar (fases fáceis) e empilhar veículos
    dentro da faixa de saída dos que já estão no pátio (fases difíceis), o que
    produz correntes de bloqueio mais longas. Se o empilhamento impedir de
    posicionar todos, tenta de novo com menos viés.
    """
    best: list = []
    for attempt in range(4):
        placed = _place(rng, sizes, max(0.0, density - attempt * 0.2))
        if len(placed) >= len(sizes):
            return placed
        if len(placed) > len(best):
            best = placed
    return best


def _build_queue(rng: random.Random, departure: list, color_count: int, burst: int = QUEUE_BURST) -> tuple:
    """Simula a doca do jogo para montar uma fila sempre jogável.

    Regras modeladas (MainSceneBuilder.gd):

    * só entra na doca veículo com a faixa de saída livre;
    * ao entrar na doca o veículo libera as células do pátio;
    * cada vaga recebe uma cor diferente das que já estão na doca;
    * os ursos saem em rodízio (1..burst por veículo por rodada).

    Como todo veículo da doca está livre e a fila só pede cores que estão na
    doca, a frente da fila sempre tem quem a receba.
    """
    palette = list(COLORS)
    rng.shuffle(palette)
    palette = palette[:color_count]

    total = len(departure)
    rays = [_ray_cells(*v) for v in departure]

    occupancy: dict = {}
    for i in range(total):
        for cell in _vehicle_cells(*departure[i]):
            occupancy.setdefault(cell, set()).add(i)

    yard = set(range(total))  # veículos ainda no pátio
    dock: list = []           # [índice, restante, cor]
    queue: list = []
    colors_of: dict = {}
    next_index = 0

    def is_free(i: int) -> bool:
        for cell in rays[i]:
            owners = occupancy.get(cell)
            if owners and (owners & yard) - {i}:
                return False
        return True

    while yard or dock:
        # Enche a doca com veículos livres, cada um de uma cor nova.
        while len(dock) < DOCK_SLOTS and next_index < total:
            if not is_free(next_index):
                raise RuntimeError(f"veículo {next_index} sem saída na ordem de projeto")
            used = {entry[2] for entry in dock}
            available = [c for c in palette if c not in used]
            if not available:
                break
            color = available[rng.randrange(len(available))]
            colors_of[next_index] = color
            dock.append([next_index, VEHICLE_CAPACITY[departure[next_index][0]], color])
            yard.discard(next_index)  # saiu do pátio ao entrar na doca
            next_index += 1

        if not dock:
            raise RuntimeError("doca vazia: fase sem saída")

        for entry in dock:
            if entry[1] <= 0:
                continue
            take = min(entry[1], rng.randint(1, burst))
            queue.append([entry[2], take])
            entry[1] -= take

        for entry in [e for e in dock if e[1] <= 0]:
            dock.remove(entry)

    vehicles = [(colors_of[i], *departure[i]) for i in range(total)]

    # Funde blocos vizinhos da mesma cor (acontece quando só um veículo está
    # na doca e recebe ursos em rodadas seguidas).
    merged: list = []
    for color, amount in queue:
        if merged and merged[-1][0] == color:
            merged[-1][1] += amount
        else:
            merged.append([color, amount])

    return vehicles, merged


def _mystery_indices(rng: random.Random, queue: list, count: int) -> list[int]:
    """Índices misteriosos: só o primeiro ursinho de cada bloco importa.

    No meio de um bloco a cor já é conhecida, então marcar esses índices não
    mudaria nada para o jogador.
    """
    if count <= 0 or len(queue) <= 1:
        return []
    starts = []
    position = 0
    for i, (_, amount) in enumerate(queue):
        if i > 0:
            starts.append(position)
        position += amount
    return sorted(rng.sample(starts, min(count, len(starts))))


def _mystery_count(level_id: int, blocks: int) -> int:
    if level_id < MYSTERY_FROM_LEVEL:
        return 0
    return min(blocks - 1, level_id // MYSTERY_EVERY)


# --------------------------------------------------------------------- solver ---

def expand_queue(queue: list) -> list[str]:
    out: list[str] = []
    for color, amount in queue:
        out.extend([color] * amount)
    return out


_B36 = "0123456789abcdefghijklmnopqrstuvwxyz"
_MAX_RUN = 35


def encode_queue(queue: list) -> str:
    """Fila em run-length: 2 caracteres por bloco (cor e quantidade em base36).

    Blocos maiores que 35 são partidos em pedaços da mesma cor; a decodificação
    funde tudo de volta.
    """
    out: list[str] = []
    for color, amount in queue:
        digit = _B36[COLORS.index(color)]
        while amount > 0:
            take = min(amount, _MAX_RUN)
            out.append(digit)
            out.append(_B36[take])
            amount -= take
    return "".join(out)


def decode_queue(text: str) -> list:
    """Desfaz `encode_queue`, fundindo blocos vizinhos da mesma cor."""
    if len(text) % 2 != 0:
        raise ValueError("fila com número ímpar de caracteres")
    out: list = []
    for i in range(0, len(text), 2):
        color = int(text[i], 36)
        amount = int(text[i + 1], 36)
        if out and out[-1][0] == color:
            out[-1][1] += amount
        else:
            out.append([color, amount])
    return out


def decode_level(level: dict) -> dict:
    """Expande o formato compacto do JSON para o formato usado pelo solver."""
    return {
        "id": level["id"],
        "dock_slots": DOCK_SLOTS,
        "queue": [[COLORS[c], amount] for c, amount in decode_queue(level["queue"])],
        "mystery": level["mystery"],
        "vehicles": [
            {"color": COLORS[v[0]], "size": v[1], "x": v[2], "y": v[3], "dir": DIRS[v[4]]}
            for v in level["vehicles"]
        ],
    }


def solve(level: dict) -> list[int] | None:
    """Joga a fase com a mesma estratégia de um jogador atento.

    Sempre que possível embarca a cor da frente da fila; se a fase travar,
    devolve ``None``. Como as cores vêm em blocos, essa estratégia gulosa é
    completa para as fases geradas aqui.
    """
    vehicles = level["vehicles"]
    total = len(vehicles)
    queue = expand_queue(level["queue"])
    slots = level["dock_slots"]

    cells_of = []
    for v in vehicles:
        length = VEHICLE_CELLS[v["size"]]
        horizontal = v["dir"] in ("LEFT", "RIGHT")
        cells_of.append(
            [(v["x"] + k, v["y"]) if horizontal else (v["x"], v["y"] + k) for k in range(length)]
        )

    owner: dict = {}
    for i, cells in enumerate(cells_of):
        for cell in cells:
            owner[cell] = owner.get(cell, 0) | (1 << i)

    blockers = []
    for v in vehicles:
        length = VEHICLE_CELLS[v["size"]]
        x, y, direction = v["x"], v["y"], v["dir"]
        if direction == "UP":
            ray = [(x, yy) for yy in range(y - 1, -1, -1)]
        elif direction == "DOWN":
            ray = [(x, yy) for yy in range(y + length, GRID_ROWS)]
        elif direction == "LEFT":
            ray = [(xx, y) for xx in range(x - 1, -1, -1)]
        else:
            ray = [(xx, y) for xx in range(x + length, GRID_COLS)]
        mask = 0
        for cell in ray:
            mask |= owner.get(cell, 0)
        blockers.append(mask)

    yard = (1 << total) - 1
    docked: list[list[int]] = []  # [índice do veículo, ursinhos restantes]
    position = 0
    order: list[int] = []

    while position < len(queue):
        # Embarque automático: todo veículo na doca cuja cor está na frente.
        while position < len(queue):
            color = queue[position]
            match = next((k for k, (bi, rem) in enumerate(docked) if rem > 0 and vehicles[bi]["color"] == color), -1)
            if match < 0:
                break
            docked[match][1] -= 1
            position += 1
        docked = [d for d in docked if d[1] > 0]
        if position >= len(queue):
            break
        if len(docked) >= slots:
            return None

        front = queue[position]
        free = slots - len(docked)
        candidates = [i for i in range(total) if (yard >> i) & 1 and not yard & blockers[i]]
        if free <= 1:
            # Mesma guarda do jogo: com uma vaga só, ela fica reservada para a
            # cor da frente — a menos que já exista um veículo na doca dela.
            has_receiver = any(vehicles[bi]["color"] == front and rem > 0 for bi, rem in docked)
            if not has_receiver:
                candidates = [i for i in candidates if vehicles[i]["color"] == front]
        else:
            candidates.sort(key=lambda i: vehicles[i]["color"] != front)
        if not candidates:
            return None

        pick = candidates[0]
        yard &= ~(1 << pick)
        docked.append([pick, VEHICLE_CAPACITY[vehicles[pick]["size"]]])
        order.append(pick)

    return order if position >= len(queue) else None


# ------------------------------------------------------------------ validação ---

def validate_level(level: dict, expected_id: int | None = None) -> list[str]:
    """Confere estrutura e jogabilidade. Devolve a lista de problemas."""
    problems: list[str] = []
    level_id = level.get("id")

    if expected_id is not None and level_id != expected_id:
        problems.append(f"id {level_id} fora de ordem (esperado {expected_id})")
    if not level.get("vehicles"):
        problems.append("sem veículos")

    occupied: set = set()
    total_capacity = 0
    for index, v in enumerate(level.get("vehicles", [])):
        if len(v) != 5:
            problems.append(f"veículo {index} com {len(v)} campos (esperado 5)")
            continue
        color, size, x, y, direction = v
        if not 0 <= color < len(COLORS):
            problems.append(f"veículo {index} com cor inválida {color}")
            continue
        if size not in VEHICLE_CELLS:
            problems.append(f"veículo {index} com tamanho inválido {size}")
            continue
        if not 0 <= direction < len(DIRS):
            problems.append(f"veículo {index} com direção inválida {direction}")
            continue
        length = VEHICLE_CELLS[size]
        horizontal = DIRS[direction] in ("LEFT", "RIGHT")
        cells = [(x + k, y) if horizontal else (x, y + k) for k in range(length)]
        for cx, cy in cells:
            if not (0 <= cx < GRID_COLS and 0 <= cy < GRID_ROWS):
                problems.append(f"veículo {index} fora do pátio em ({cx},{cy})")
            if (cx, cy) in occupied:
                problems.append(f"veículo {index} sobrepõe outro em ({cx},{cy})")
            occupied.add((cx, cy))
        total_capacity += VEHICLE_CAPACITY[size]

    queue = decode_queue(level.get("queue", ""))
    if not queue:
        problems.append("fila vazia")
    queue_total = 0
    for color, amount in queue:
        if not 0 <= color < len(COLORS):
            problems.append(f"fila com cor inválida {color}")
        if amount <= 0:
            problems.append(f"fila com quantidade inválida {amount}")
        queue_total += amount
    if queue_total != total_capacity:
        problems.append(f"fila com {queue_total} ursinhos, veículos somam {total_capacity}")

    for i in range(1, len(queue)):
        if queue[i][0] == queue[i - 1][0]:
            problems.append("fila com blocos de cor repetidos (deveriam estar fundidos)")
            break

    starts = set()
    position = 0
    for i, (_, amount) in enumerate(queue):
        if i > 0:
            starts.add(position)
        position += amount
    mystery = level.get("mystery", [])
    if mystery != sorted(set(mystery)):
        problems.append("índices misteriosos fora de ordem ou repetidos")
    for index in mystery:
        if index not in starts:
            problems.append(f"índice misterioso {index} não é início de bloco")

    if not problems and solve(decode_level(level)) is None:
        problems.append("fase sem solução")

    return problems


# ------------------------------------------------------------------ geração ---

def generate_level(level_id: int) -> dict:
    rng = random.Random(_seed(level_id))
    bears, color_count, density = level_profile(level_id)

    sizes = _sizes_for_bears(rng, bears)
    placed = _build_layout(rng, sizes, density)
    departure = list(reversed(placed))
    vehicles, queue = _build_queue(rng, departure, color_count)
    mystery = _mystery_indices(rng, queue, _mystery_count(level_id, len(queue)))

    return {
        "id": level_id,
        "difficulty": difficulty_label(bears),
        "queue": encode_queue(queue),
        "mystery": mystery,
        "vehicles": [[COLORS.index(c), s, x, y, DIRS.index(d)] for c, s, x, y, d in vehicles],
    }


def build_document(total: int) -> dict:
    levels = []
    for level_id in range(1, total + 1):
        level = generate_level(level_id)
        problems = validate_level(level, level_id)
        if problems:
            raise SystemExit(f"fase {level_id} inválida: " + "; ".join(problems))
        levels.append(level)
    return {
        "version": FORMAT_VERSION,
        "grid": [GRID_COLS, GRID_ROWS],
        "dock_slots": DOCK_SLOTS,
        "colors": list(COLORS),
        "dirs": list(DIRS),
        "total_levels": total,
        "levels": levels,
    }


def write_document(document: dict, output: Path, pretty: bool) -> None:
    if pretty:
        text = json.dumps(document, indent=2, ensure_ascii=False)
    else:
        text = json.dumps(document, separators=(",", ":"), ensure_ascii=False)
    output.write_text(text + "\n", encoding="utf-8")


# --------------------------------------------------------------------- trava ---
# As fases publicadas são um contrato com quem já está jogando: a fase 30 não
# pode mudar depois de publicada. O lock registra tudo o que influencia o
# resultado (regras do jogo e curva de dificuldade) e o gerador recusa rodar
# quando algo mudou — a menos que se peça --force explicitamente.

def curve_signature() -> dict:
    """Tudo o que muda o conteúdo das fases."""
    return {
        "format_version": FORMAT_VERSION,
        "grid": [GRID_COLS, GRID_ROWS],
        "dock_slots": DOCK_SLOTS,
        "colors": list(COLORS),
        "dirs": list(DIRS),
        "vehicle_cells": {str(k): v for k, v in sorted(VEHICLE_CELLS.items())},
        "vehicle_capacity": {str(k): v for k, v in sorted(VEHICLE_CAPACITY.items())},
        "start_bears": START_BEARS,
        "bears_per_level": BEARS_PER_LEVEL,
        "start_colors": START_COLORS,
        "colors_every": COLORS_EVERY,
        "density_base": DENSITY_BASE,
        "density_gain": DENSITY_GAIN,
        "density_ramp": DENSITY_RAMP,
        "queue_burst": QUEUE_BURST,
        "mystery_from_level": MYSTERY_FROM_LEVEL,
        "mystery_every": MYSTERY_EVERY,
    }


def lock_path(output: Path) -> Path:
    return output.with_name(output.stem + ".lock.json")


def _diff_signature(old: dict, new: dict) -> list[str]:
    changes = []
    for key in sorted(set(old) | set(new)):
        if old.get(key) != new.get(key):
            changes.append(f"{key}: {old.get(key)!r} -> {new.get(key)!r}")
    return changes


def _check_guards(output: Path, document: dict, force: bool) -> None:
    """Recusa a sobrescrita quando ela invalidaria fases já publicadas."""
    new_levels = document["levels"]
    new_total = len(new_levels)
    problems: list[str] = []

    if output.exists():
        try:
            existing = json.loads(output.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError) as exc:
            problems.append(f"não consegui ler {output} ({exc}); use --force para sobrescrever")
            existing = None

        if existing is not None:
            old_levels = existing.get("levels", [])
            old_total = len(old_levels)

            if new_total < old_total:
                problems.append(
                    f"o arquivo atual tem {old_total} fases e este comando geraria {new_total}; "
                    f"as fases {new_total + 1}-{old_total} seriam apagadas"
                )

            changed = [
                old.get("id", i + 1)
                for i, (old, new) in enumerate(zip(old_levels, new_levels))
                if old != new
            ]
            if changed:
                preview = ", ".join(str(i) for i in changed[:8])
                more = f" (+{len(changed) - 8})" if len(changed) > 8 else ""
                problems.append(
                    f"{len(changed)} fase(s) já publicada(s) mudariam de conteúdo: {preview}{more}"
                )

    lock = lock_path(output)
    signature = curve_signature()
    if lock.exists():
        try:
            recorded = json.loads(lock.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            recorded = None
        if recorded is not None:
            changes = _diff_signature(recorded.get("curve", {}), signature)
            if changes:
                problems.append("a curva de dificuldade mudou desde a última geração:\n    " + "\n    ".join(changes))

    if problems and not force:
        raise SystemExit(
            "Geração bloqueada para não invalidar fases já publicadas:\n\n  - "
            + "\n  - ".join(problems)
            + "\n\nSe a mudança é intencional (ex.: ainda não há jogadores com essas fases), "
            "rode de novo com --force.\n"
        )


def write_lock(output: Path, document: dict) -> None:
    lock = lock_path(output)
    payload = {
        "curve": curve_signature(),
        "total_levels": len(document["levels"]),
        "levels_sha256": hashlib.sha256(
            json.dumps(document["levels"], separators=(",", ":"), sort_keys=True).encode()
        ).hexdigest(),
    }
    lock.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


# ----------------------------------------------------------------------- CLI ---

def _verify(path: Path) -> int:
    document = json.loads(path.read_text(encoding="utf-8"))
    levels = document.get("levels", [])
    if document.get("version") != FORMAT_VERSION:
        print(f"versão {document.get('version')} (esperado {FORMAT_VERSION})")
    if document.get("total_levels") != len(levels):
        print(f"total_levels={document.get('total_levels')} mas há {len(levels)} fases")

    failures = 0
    for index, level in enumerate(levels, start=1):
        problems = validate_level(level, index)
        if problems:
            failures += 1
            print(f"fase {level.get('id')}: " + "; ".join(problems))

    print(f"{len(levels) - failures}/{len(levels)} fases válidas em {path}")
    return 0 if failures == 0 else 1


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="Gera e valida as fases do PetBusJam.")
    parser.add_argument("total", nargs="?", type=int, default=DEFAULT_TOTAL, help=f"quantidade de fases (padrão {DEFAULT_TOTAL})")
    parser.add_argument("--out", type=Path, default=Path(DEFAULT_OUTPUT), help=f"arquivo de saída (padrão {DEFAULT_OUTPUT})")
    parser.add_argument("--pretty", action="store_true", help="grava indentado (arquivo maior, só para inspeção)")
    parser.add_argument("--verify", action="store_true", help="só valida o arquivo existente")
    parser.add_argument(
        "--force",
        action="store_true",
        help="sobrescreve mesmo que isso mude ou apague fases já publicadas",
    )
    args = parser.parse_args(argv)

    if args.verify:
        return _verify(args.out)

    if args.total < 1:
        parser.error("a quantidade de fases deve ser pelo menos 1")

    document = build_document(args.total)
    _check_guards(args.out, document, args.force)
    write_document(document, args.out, args.pretty)
    write_lock(args.out, document)
    size_mb = args.out.stat().st_size / (1024 * 1024)
    print(f"{args.total} fases geradas e validadas em {args.out} ({size_mb:.2f} MB)")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
