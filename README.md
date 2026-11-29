# PetBusJam Data & Level Generator 🚌🐾

Repositório de conteúdo do **PetBusJam** (Godot 4). Serve para duas coisas:

1. **Servidor de fases**: publica o `levels.json` via GitHub Raw, permitindo
   atualizar/adicionar fases sem enviar uma build nova para a Google Play.
2. **Gerador procedural**: script Python 3 que cria, valida e escala as fases.

Todas as fases publicadas são **solucionáveis** segundo as regras reais do jogo,
e a geração é **determinística**: a fase 37 é sempre a mesma, hoje e daqui a um
ano, em qualquer máquina.

---

## 📂 Estrutura

| Arquivo | Papel |
| --- | --- |
| `levels.json` | Base oficial de fases (50 níveis de teste, ~20 KB). |
| `levels.lock.json` | Trava: registra a curva e o hash das fases publicadas. |
| `generator.py` | Gera e valida as fases. Só usa a biblioteca padrão. |
| `verify_levels.py` | Verificador independente: busca exaustiva por uma solução. |
| `README.md` | Este arquivo. |
| `INTEGRATION.md` | Como o jogo consome as fases. |

---

## 🎮 Regras do jogo (espelhadas pelo gerador)

| Constante | Valor |
| --- | --- |
| Pátio | 19 × 17 células |
| Células por veículo | 2, 3, 4 e 5 (tamanhos 1 a 4) |
| Capacidade | 4, 6, 8 e 12 ursinhos |
| Vagas de dock | 4 abertas (7 caixas: 2 moedas + 4 abertas + 1 anúncio) |
| Cores | `red`, `blue`, `yellow`, `green`, `purple`, `brown`, `pink`, `cyan`, `orange` |
| Direções de saída | `UP`, `DOWN`, `LEFT`, `RIGHT` |

Um veículo só pode entrar na doca quando a faixa à frente dele está livre. Ao
entrar, ele **libera as células do pátio** e fica preso à vaga até embarcar
todos os ursinhos. A fila é consumida da frente, um ursinho por vez.

### Como a solvabilidade é garantida

1. O layout é montado **de trás para frente**: cada veículo só é posicionado se
   a saída dele já estiver livre dos veículos posicionados antes. A ordem
   inversa de posicionamento é, portanto, uma ordem de saída válida.
2. A fila é montada **simulando a doca**: só entra veículo com saída livre, cada
   vaga recebe uma cor diferente das que já estão lá, e os ursinhos saem em
   rodízio (1 a 3 por veículo por rodada).

Como todo veículo da doca está livre e a fila só pede cores que estão na doca,
a frente da fila sempre tem quem a receba.

---

## 📄 Formato do `levels.json` (versão 2)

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
      "vehicles": [[4, 1, 1, 1, 2], [6, 1, 5, 9, 2]]
    }
  ]
}
```

- `queue`: fila em **run-length**, 2 caracteres por bloco: o primeiro é a cor
  (índice em `colors`, base 36) e o segundo a quantidade (base 36). Blocos
  maiores que 35 são partidos em pedaços da mesma cor. `"4161"` = 4 ursinhos da
  cor 1, depois 6 ursinhos da cor 4.
- `vehicles`: cada item é `[cor, tamanho, x, y, direção]`, com índices em
  `colors`/`dirs`. `x, y` é a âncora: a célula mais à esquerda (veículos
  horizontais) ou mais acima (verticais). O veículo ocupa `tamanho` células a
  partir dela, na direção `LEFT/RIGHT` (horizontal) ou `UP/DOWN` (vertical).
- `mystery`: índices da fila que aparecem como `?` até chegar na frente. Só o
  primeiro ursinho de cada bloco importa — no meio do bloco a cor já é conhecida.
- `difficulty`: rótulo derivado do total de ursinhos (`easy` ≤ 50,
  `medium` ≤ 100, `hard` ≤ 160, `expert` > 160).

---

## ⚙️ Uso

Gerar (padrão: 50 fases em `levels.json`):

```bash
python generator.py
python generator.py 200
python generator.py 200 --out teste.json
```

Validar um arquivo existente (estrutura + jogabilidade):

```bash
python generator.py --verify
python verify_levels.py levels.json
```

`verify_levels.py` é independente do gerador: decodifica o JSON por conta própria
e procura qualquer sequência vencedora por busca exaustiva com memoização.

### Determinismo

A semente de cada fase vem de `blake2b("petbusjam/level/<id>")`, então:

- rodar duas vezes gera arquivos idênticos;
- `python generator.py 200` mantém as fases 1–50 exatamente como estavam e só
  acrescenta as novas.

### Trava contra invalidar fases publicadas

`levels.lock.json` guarda a assinatura da curva (regras do jogo + constantes de
dificuldade) e o hash das fases geradas. Antes de gravar, o gerador recusa a
operação quando ela mudaria o que já foi publicado:

| Situação | Resultado |
| --- | --- |
| Gerar o mesmo total | ✅ grava (conteúdo idêntico) |
| Gerar mais fases | ✅ preserva as existentes |
| Gerar menos fases | ❌ bloqueia (apagaria o fim do arquivo) |
| Mudar qualquer constante da curva | ❌ bloqueia e mostra o que mudou |
| Mudar a lógica de geração | ❌ bloqueia e lista as fases afetadas |

Exemplo de bloqueio:

```
Geração bloqueada para não invalidar fases já publicadas:

  - 151 fase(s) já publicada(s) mudariam de conteúdo: 1, 2, 3, 4, 5, 6, 7, 8 (+143)
  - a curva de dificuldade mudou desde a última geração:
    start_bears: 22 -> 24

Se a mudança é intencional (ex.: ainda não há jogadores com essas fases),
rode de novo com --force.
```

Use `--force` só quando for intencional (antes de publicar, ou num reset
combinado). Depois de publicar, trate a curva como congelada: para deixar o jogo
mais difícil, acrescente fases no fim em vez de mexer no começo.

### Curva de dificuldade

A fase 1 começa com **22 ursinhos** e cada fase acrescenta **4**. As cores são
liberadas a cada 7 fases, de 2 até 9.

| Fase | Ursinhos | Veículos | Cores | Perfil |
| --- | --- | --- | --- | --- |
| 1 | 22 | ~4 | 2 | tutorial |
| 10 | 58 | ~7 | 3 | médio |
| 20 | 98 | ~16 | 4 | médio |
| 35 | 158 | ~19 | 6 | difícil |
| 50 | 218 | ~27 | 9 | especialista |

Para mudar a curva, ajuste `START_BEARS`, `BEARS_PER_LEVEL`, `START_COLORS` e
`COLORS_EVERY` no topo do `generator.py`.

---

## 🚀 Publicação

```bash
python generator.py
python generator.py --verify
git add levels.json levels.lock.json
git commit -m "feat: regenerate levels"
git push origin main
```

O jogo busca o arquivo no GitHub Raw e guarda um cache local. Veja
[INTEGRATION.md](INTEGRATION.md).

> Commite o `levels.lock.json` junto com o `levels.json`: é ele que impede uma
> regeneração acidental de mudar fases que já estão na mão dos jogadores.
