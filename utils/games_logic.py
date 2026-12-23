from __future__ import annotations

from dataclasses import dataclass, field

RPS_CHOICES: tuple[str, ...] = ("piedra", "papel", "tijera")
RPS_LABELS: dict[str, str] = {
    "piedra": "Piedra",
    "papel": "Papel",
    "tijera": "Tijera",
}
RPS_EMOJIS: dict[str, str] = {
    "piedra": "🪨",
    "papel": "📄",
    "tijera": "✂️",
}
_RPS_BEATS: dict[str, str] = {
    "piedra": "tijera",
    "papel": "piedra",
    "tijera": "papel",
}


def evaluate_rps(choice_1: str, choice_2: str) -> int:
    """Devuelve 0 si es empate, 1 si gana jugador 1, 2 si gana jugador 2."""
    c1 = choice_1.lower().strip()
    c2 = choice_2.lower().strip()
    if c1 not in _RPS_BEATS or c2 not in _RPS_BEATS:
        raise ValueError(f"Elección PPT inválida: {choice_1!r}, {choice_2!r}")
    if c1 == c2:
        return 0
    return 1 if _RPS_BEATS[c1] == c2 else 2


_TTT_LINES: tuple[tuple[int, int, int], ...] = (
    (0, 1, 2),
    (3, 4, 5),
    (6, 7, 8),
    (0, 3, 6),
    (1, 4, 7),
    (2, 5, 8),
    (0, 4, 8),
    (2, 4, 6),
)


@dataclass
class TicTacToeBoard:
    cells: list[int] = field(default_factory=lambda: [0] * 9)

    def can_play(self, idx: int) -> bool:
        return 0 <= idx < 9 and self.cells[idx] == 0

    def play(self, idx: int, mark: int) -> bool:
        if mark not in (1, 2) or not self.can_play(idx):
            return False
        self.cells[idx] = mark
        return True

    def check_winner(self) -> tuple[int, tuple[int, int, int] | None]:
        for a, b, c in _TTT_LINES:
            v = self.cells[a]
            if v != 0 and v == self.cells[b] == self.cells[c]:
                return v, (a, b, c)
        return 0, None

    def is_full(self) -> bool:
        return all(v != 0 for v in self.cells)


@dataclass
class Connect4Board:
    ROWS: int = 6
    COLS: int = 7
    grid: list[list[int]] = field(
        default_factory=lambda: [[0] * 7 for _ in range(6)]
    )

    def can_drop(self, col: int) -> bool:
        return 0 <= col < self.COLS and self.grid[0][col] == 0

    def drop(self, col: int, disc: int) -> int | None:
        if disc not in (1, 2) or not self.can_drop(col):
            return None
        for row in range(self.ROWS - 1, -1, -1):
            if self.grid[row][col] == 0:
                self.grid[row][col] = disc
                return row
        return None

    def check_winner(self) -> tuple[int, list[tuple[int, int]] | None]:
        directions = ((0, 1), (1, 0), (1, 1), (1, -1))
        for r in range(self.ROWS):
            for c in range(self.COLS):
                disc = self.grid[r][c]
                if disc == 0:
                    continue
                for dr, dc in directions:
                    coords = [(r + dr * k, c + dc * k) for k in range(4)]
                    if all(
                        0 <= nr < self.ROWS
                        and 0 <= nc < self.COLS
                        and self.grid[nr][nc] == disc
                        for nr, nc in coords
                    ):
                        return disc, coords
        return 0, None

    def is_full(self) -> bool:
        return all(self.grid[0][c] != 0 for c in range(self.COLS))

    def render_grid(self, winning_cells: set[tuple[int, int]] | None = None) -> str:
        win = winning_cells or set()
        rows_str: list[str] = []
        for r in range(self.ROWS):
            line: list[str] = []
            for c in range(self.COLS):
                if (r, c) in win:
                    line.append("🌟")
                elif self.grid[r][c] == 1:
                    line.append("🔴")
                elif self.grid[r][c] == 2:
                    line.append("🟡")
                else:
                    line.append("⚫")
            rows_str.append("".join(line))
        rows_str.append("1️⃣2️⃣3️⃣4️⃣5️⃣6️⃣7️⃣")
        return "\n".join(rows_str)
