# Integração — PetBusJam (Godot 4) × petbusjam-data

Como o jogo consome as fases publicadas neste repositório.

---

## 1. Arquitetura

```
petbusjam-data (GitHub)                    PetBusJam (Godot 4)
┌──────────────────────┐   HTTP GET      ┌───────────────────────┐
│ levels.json          │ ──────────────► │ LevelManager (autoload)│
│ generator.py         │                 │  ├─ cache local        │
└──────────────────────┘                 │  └─ fallback procedural│
                                          └───────────┬───────────┘
                                                      │ fase decodificada
                                          ┌───────────▼───────────┐
                                          │ MainSceneBuilder      │
                                          └───────────────────────┘
```

- **Fonte da verdade**: `levels.json` no GitHub Raw.
- **Cache**: `user://levels_cache.json`, gravado a cada download bem-sucedido.
- **Fallback**: se não houver nuvem nem cache, `MainSceneBuilder._generate_level()`
  monta a fase localmente (o jogo nunca fica sem fase).

---

## 2. Publicar novas fases

```bash
python generator.py           # gera e valida (50 fases)
python generator.py --verify  # confere o arquivo
git add levels.json levels.lock.json
git commit -m "feat: regenerate levels"
git push origin main
```

A geração é determinística: acrescentar fases (`python generator.py 200`) não
altera as fases já publicadas. O `levels.lock.json` registra a curva e o hash
das fases; se uma mudança fosse alterar fases já publicadas, o gerador recusa e
só aceita com `--force`. Commite o lock junto com o `levels.json`.

---

## 3. `scripts/LevelManager.gd` (autoload)

```gdscript
extends Node

const LEVELS_URL := "https://raw.githubusercontent.com/rodrigodeag/petbusjam-data/main/levels.json"
const CACHE_PATH := "user://levels_cache.json"
const REQUEST_TIMEOUT := 15.0

signal levels_ready

var _levels: Dictionary = {}  # id -> fase decodificada

func _ready() -> void:
	_load_cache()
	_fetch_remote()

func has_levels() -> bool:
	return not _levels.is_empty()

func level_count() -> int:
	return _levels.size()

func get_level(level_id: int) -> Dictionary:
	return _levels.get(level_id, {})

func _load_cache() -> void:
	if not FileAccess.file_exists(CACHE_PATH):
		return
	var file := FileAccess.open(CACHE_PATH, FileAccess.READ)
	if file == null:
		return
	var text := file.get_as_text()
	file.close()
	_ingest(text)

func _fetch_remote() -> void:
	var http := HTTPRequest.new()
	http.timeout = REQUEST_TIMEOUT
	add_child(http)
	http.request_completed.connect(_on_completed.bind(http))
	if http.request(LEVELS_URL) != OK:
		http.queue_free()

func _on_completed(result: int, code: int, _headers: PackedStringArray, body: PackedByteArray, http: HTTPRequest) -> void:
	http.queue_free()
	if result != HTTPRequest.RESULT_SUCCESS or code != 200:
		return
	var text := body.get_string_from_utf8()
	if not _ingest(text):
		return
	var file := FileAccess.open(CACHE_PATH, FileAccess.WRITE)
	if file:
		file.store_string(text)
		file.close()

func _ingest(text: String) -> bool:
	var data = JSON.parse_string(text)
	if typeof(data) != TYPE_DICTIONARY or not data.has("levels"):
		return false

	var colors: Array = data.get("colors", [])
	var dirs: Array = data.get("dirs", [])
	var dock_slots: int = int(data.get("dock_slots", 5))

	var parsed: Dictionary = {}
	for raw in data["levels"]:
		var level := _decode_level(raw, colors, dirs, dock_slots)
		if not level.is_empty():
			parsed[int(level["id"])] = level
	if parsed.is_empty():
		return false

	_levels = parsed
	levels_ready.emit()
	return true

# Formato compacto do JSON -> formato usado pelo MainSceneBuilder.
# vehicle = [cor, tamanho, x, y, direção]; queue = string run-length (cor+qtd).
const B36 := "0123456789abcdefghijklmnopqrstuvwxyz"

func _b36(ch: String) -> int:
	return B36.find(ch)

func _decode_level(raw: Dictionary, colors: Array, dirs: Array, dock_slots: int) -> Dictionary:
	if not raw.has("vehicles") or not raw.has("queue"):
		return {}

	var queue: Array = []
	var text := str(raw["queue"])
	for i in range(0, text.length() - 1, 2):
		var color_index := _b36(text[i])
		var amount := _b36(text[i + 1])
		if color_index < 0 or amount < 0:
			continue
		var color := str(colors[color_index])
		for _k in range(amount):
			queue.append(color)

	var vehicles: Array = []
	for v in raw["vehicles"]:
		vehicles.append({
			"color": str(colors[int(v[0])]),
			"size": int(v[1]),
			"x": int(v[2]),
			"y": int(v[3]),
			"dir": str(dirs[int(v[4])]),
		})

	return {
		"id": int(raw["id"]),
		"dock_slots": dock_slots,
		"queue": queue,
		"mystery": raw.get("mystery", []),
		"vehicles": vehicles,
	}
```

Registre em `project.godot`:

```ini
[autoload]

MonetizationManager="*res://scripts/MonetizationManager.gd"
LevelManager="*res://scripts/LevelManager.gd"
```

---

## 4. `scripts/MainSceneBuilder.gd`

Troque `_start_level` para preferir a fase publicada e cair no gerador local
quando ela não existir:

```gdscript
func _start_level(level: int) -> void:
	_current_level = level
	_level_done = false
	level_label.text = "Nível " + str(level)
	_clear_level()

	var data := _level_data(level)
	bear_queue_node.setup_queue(data["queue"], data.get("mystery", []))
	for v in data["vehicles"]:
		var anchor := Vector2i(int(v["x"]), int(v["y"])) if v.has("x") else v["anchor"]
		_spawn_vehicle(v["color"], v["size"], v["dir"], anchor)
	_on_queue_updated()


func _level_data(level: int) -> Dictionary:
	var manager := get_node_or_null("/root/LevelManager")
	if manager != null:
		var published: Dictionary = manager.get_level(level)
		if not published.is_empty():
			return published
	return _generate_level(level)
```

> `_generate_level()` continua intacto: é a rede de segurança offline e a fonte
> das fases quando o `levels.json` ainda não chegou.

---

## 5. `scripts/BearQueueManager.gd` (ursinhos misteriosos)

O JSON marca índices da fila que devem aparecer como `?`. São sempre o primeiro
ursinho de um bloco de cor — no meio do bloco a cor já é conhecida.

```gdscript
var _mystery: Dictionary = {}   # índice absoluto na fila -> true
var _popped: int = 0            # quantos ursinhos já embarcaram

func setup_queue(colors_list: Array, mystery_indices: Array = []) -> void:
	for f in active_followers:
		if is_instance_valid(f):
			f.queue_free()
	active_followers.clear()
	pending_colors.clear()
	_mystery.clear()
	_popped = 0
	_time = 0.0

	for c in colors_list:
		pending_colors.append(str(c))
	for i in mystery_indices:
		_mystery[int(i)] = true

	var visible_count := mini(_max_visible(), pending_colors.size())
	_spacing = clampf(_path_length / float(maxi(1, visible_count)), MIN_SPACING, MAX_SPACING)

	var index := 0
	while index < visible_count and not pending_colors.is_empty():
		_spawn_bear_on_path(pending_colors.pop_front(), _slot_progress(index), _mystery.has(index))
		index += 1

	total_bears_remaining = pending_colors.size() + active_followers.size()
	queue_updated.emit()
	set_process(true)


func _spawn_bear_on_path(color_key: String, progress: float, mystery: bool = false) -> void:
	if path_node == null or path_node.curve == null:
		return

	var follower = PathFollow2D.new()
	follower.loop = false
	follower.rotates = false
	follower.progress = progress
	follower.set_meta("color", color_key)
	follower.set_meta("mystery", mystery)
	follower.add_child(_create_cute_bear_node(color_key, mystery))

	path_node.add_child(follower)
	active_followers.append(follower)


func _create_cute_bear_node(color_key: String, mystery: bool = false) -> Node2D:
	var bear = BearVisual25D.new()
	bear.idle_bounce = false
	bear.setup_bear(color_key, mystery)
	bear.scale = Vector2(BEAR_SCALE, BEAR_SCALE)
	return bear
```

Em `pop_front_bear()`, o próximo ursinho precisa saber o índice absoluto:

```gdscript
func pop_front_bear() -> String:
	if active_followers.is_empty():
		return ""

	var front = active_followers.pop_front()
	var col := "brown"
	if is_instance_valid(front):
		col = front.get_meta("color") if front.has_meta("color") else "brown"
		front.queue_free()

	total_bears_remaining = maxi(0, total_bears_remaining - 1)
	_popped += 1

	if not pending_colors.is_empty():
		var next_index := _popped + active_followers.size()
		_spawn_bear_on_path(pending_colors.pop_front(), 0.0, _mystery.has(next_index))

	queue_updated.emit()
	return col
```

E em `_process()`, revele o `?` quando o ursinho chegar à frente:

```gdscript
	for i in range(active_followers.size()):
		var follower = active_followers[i]
		if not is_instance_valid(follower):
			continue

		if i == 0 and follower.get_meta("mystery", false):
			follower.set_meta("mystery", false)
			var bear = follower.get_child(0)
			if bear is BearVisual25D:
				bear.setup_bear(str(follower.get_meta("color")))

		# ... resto do _process (waddle) inalterado
```

---

## 6. Contrato de dados

```json
{
  "version": 2,
  "grid": [19, 17],
  "dock_slots": 4,
  "colors": ["red", "blue", "yellow", "green", "purple", "brown", "pink", "cyan", "orange"],
  "dirs": ["UP", "DOWN", "LEFT", "RIGHT"],
  "total_levels": 50,
  "levels": [
    {
      "id": 1,
      "difficulty": "easy",
      "queue": "41615372426251714161",
      "mystery": [],
      "vehicles": [[6, 1, 10, 6, 2], [6, 1, 7, 7, 3]]
    }
  ]
}
```

| Campo | Tipo | Descrição |
| --- | --- | --- |
| `version` | int | Versão do formato (atual: 2). |
| `grid` | `[int, int]` | Colunas e linhas do pátio. |
| `dock_slots` | int | Vagas de embarque ativas. |
| `colors` / `dirs` | `string[]` | Tabelas usadas pelos índices das fases. |
| `levels[].queue` | `string` | Fila em run-length: 2 caracteres por bloco (cor e quantidade em base 36). |
| `levels[].mystery` | `int[]` | Índices da fila exibidos como `?`. |
| `levels[].vehicles` | `[[int,int,int,int,int]]` | `[cor, tamanho, x, y, direção]`. |

`x, y` é a âncora: célula mais à esquerda (horizontal) ou mais acima (vertical).
O veículo ocupa `tamanho` células a partir dela.

---

## 7. Checklist de teste

1. `python generator.py --verify` → todas as fases válidas.
2. `python verify_levels.py levels.json` → nenhuma fase insolúvel.
3. No jogo, com internet: o log mostra `LevelManager` carregando as fases.
4. No jogo, sem internet e com cache: as fases continuam iguais.
5. No jogo, sem internet e sem cache: `_generate_level()` assume e o jogo roda.
