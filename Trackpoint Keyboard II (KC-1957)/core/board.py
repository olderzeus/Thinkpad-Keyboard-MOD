"""BoardDef (.cfg) 解析器 —— 直接沿用 ku1255 的 INI 式 6 段格式。

段结构（与 ku1255 完全一致，不重设计）：
    [board_name]                  单行：板型号 / FRU
    [board_label]                 单行：人类可读标签
    [default_logical_layout_name] 单行：默认键名表（对应 assets/logical_layouts/<name>.csv）
    [key_id]                      网格：每行=一个物理键行，单元=HID 用法码（十六进制，逗号分隔）
    [key_address]                 与 key_id 同构网格：电气矩阵坐标
    [key_width]                   与 key_id 同构网格：键帽宽（十进制，1u = 48）

约定（沿用 ku1255，并固化本工具的关键语义）：
    * 单元内 " "（空格）或空串表示「无键」（空槽）。
    * 行尾 `# ...` 为注释，解析时按首个 `#` 截断（含段头 `[key_id] # 注释` 形式）。
    * key_id  = 板体原生默认键码（HID 用法页 0x07 的十六进制值）。
               约定 **key_id == 0xFF 表示 Fn 键**（无标准 HID 码，固件侧特殊处理；
               旧 0xAF 已恢复为固件内部哨兵码，不再表示 Fn）。
    * key_address = 板体电气矩阵的 Col/Row 编码（两位十六进制，格式与 Sonix 同构）。
               **本工具的直接依据**：`key_address = (row << 4) | col`，取值即固件
               矩阵坐标（row 0–15、col 0–7），改写层按 `idx = row*8 + col` 直接
               定位键码表单元。
               **不做型号判断、也不比较与"原厂值"的相似度** —— 整张矩阵都可自定义，
               `key_id` 只是该盘体的默认值，因此合规性只看 cfg 自身是否自洽
               （见 `BoardDef.issues()`）。
               约定 **key_address == 0xFF 表示该键位于独立 GPIO（非矩阵扫描）**。
    * key_width = 键帽宽度，单位 1u = 48（十进制），仅用于布局展示。
    * 三张网格（key_id / key_address / key_width）逐位对齐：同一行号、同一列号指向同一物理键。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Iterable, Iterator, List, Optional

# ---------------------------------------------------------------------------
# 数据模型
# ---------------------------------------------------------------------------

_EMPTY = " "  # 空槽标记（与 ku1255 一致）

# 关键约定（见模块 docstring）
# 2026-11-30 用户口径：Fn 的 key_id 直接定为 0xFF（旧值 0xAF 作废）。
# 注意 key_id 与 key_address 是两个独立字段，取值 0xFF 含义不同：
#   key_id == 0xFF      → Fn 键（无标准 HID 码），可多个（矩阵 + GPIO 并行 OR）
#   key_address == 0xFF → 该键位于独立 GPIO（非矩阵扫描）
FN_KEY_ID = 0xFF        # key_id == 0xFF 表示 Fn 键
LCTRL_KEY_ID = 0xE0     # key_id == 0xE0 表示左 Ctrl
GPIO_SENTINEL = 0xFF    # key_address == 0xFF 表示独立 GPIO 键（非矩阵扫描）

# 设计约束（2026-11-14 用户口径，用于降低改写层复杂度）：
#   GPIO(0xFF) 键只允许是 Fn 或 LCtrl，且**全盘至多 1 个**（硬件只有 1 路 P0.6，
#   0 个也合法）。「Fn 与 LCtrl 同在 GPIO」物理上不存在。
# 理由：GPIO 键不经过矩阵键码表，改写层无法用统一的矩阵表处理；
#       把 GPIO 收敛到「至多一个、身份已知」，才能对每种情况给出确定行为。
GPIO_ALLOWED_KEY_IDS = frozenset({FN_KEY_ID, LCTRL_KEY_ID})


@dataclass(frozen=True)
class BoardIssue:
    """盘体定义与设计约束的冲突项。"""

    level: str      # "error"（阻止生成固件） / "warning"（可继续，但需告知）
    code: str       # 机器可读标识
    message: str    # 面向用户的中文说明


@dataclass
class KeyCell:
    """电气矩阵中的一个槽位（可能无键）。"""

    row: int
    col: int
    key_id: Optional[int] = None      # 板体原生键码（HID 用法页 0x07）；None = 空槽
    address: Optional[int] = None     # 板体矩阵 Col/Row 编码；0xFF=GPIO；None = 空槽
    width: Optional[int] = None       # 键帽宽（1u=48，十进制），0 / None = 无键

    @property
    def is_empty(self) -> bool:
        return self.key_id is None

    @property
    def is_fn(self) -> bool:
        """是否为 Fn 键（key_id == 0xFF）。"""
        return self.key_id == FN_KEY_ID

    @property
    def is_gpio(self) -> bool:
        """是否为独立 GPIO 键（key_address == 0xFF）。"""
        return self.address == GPIO_SENTINEL

    @property
    def is_matrix(self) -> bool:
        """是否在电气矩阵中（非 GPIO、非空槽）。"""
        return (not self.is_empty) and (not self.is_gpio)


@dataclass
class BoardDef:
    board_name: str
    board_label: str
    default_logical_layout: str
    grid: List[List[KeyCell]] = field(default_factory=list)  # [row][col]

    # -- 维度 ---------------------------------------------------------------
    @property
    def rows(self) -> int:
        return len(self.grid)

    @property
    def cols(self) -> int:
        return max((len(r) for r in self.grid), default=0)

    # -- 迭代器 -------------------------------------------------------------
    def present_keys(self) -> Iterator[KeyCell]:
        for row in self.grid:
            for cell in row:
                if not cell.is_empty:
                    yield cell

    def iter_row(self, r: int) -> Iterator[KeyCell]:
        for cell in self.grid[r]:
            yield cell

    def cell_at(self, r: int, c: int) -> Optional[KeyCell]:
        if 0 <= r < len(self.grid) and 0 <= c < len(self.grid[r]):
            return self.grid[r][c]
        return None

    def validate(self) -> None:
        """**加载级**校验：只看 cfg 自身的结构/矩阵信息是否自洽。

        明确不做的事（用户口径）：
        - 不检查键宽是否好看、是否非零 —— 那是显示问题，不能阻止加载；
          解析时已对有键的槽给 1u=48 兜底，渲染层自行处理。
        - 不检查 Fn/LCtrl 是否重复、GPIO 身份是否合法 —— 那些是**定义错误**，
          属于执行 MOD 前的最终检查（见 `mod_issues()`），不限制初始加载显示。
        """
        if self.rows == 0:
            raise BoardCfgError("board 没有任何键行（key_id 为空）")
        # 三网格逐位对齐在 parse_cfg 里已保证；这里只防止空行。
        for r, row in enumerate(self.grid):
            if len(row) == 0:
                raise BoardCfgError(f"第 {r} 行没有任何槽位")

    # -- 设计约束校验 -------------------------------------------------------
    def gpio_keys(self) -> List[KeyCell]:
        """所有 GPIO（address=0xFF）键。"""
        return [c for c in self.present_keys() if c.is_gpio]

    def keys_with_id(self, key_id: int) -> List[KeyCell]:
        """所有 key_id 等于给定值的键。"""
        return [c for c in self.present_keys() if c.key_id == key_id]

    def mod_issues(self) -> List[BoardIssue]:
        """**执行 MOD（生成补丁固件）前**的最终检查：设计约束 + 提示。

        这些属于「定义错误」（如多重 Fn / LCtrl、GPIO 身份非法），
        **不阻止 cfg 的初始加载与显示**；加载只看 `structure_issues()`。
        约束（2026-11-26 新需求口径）：
          1. GPIO(0xFF) 键只能是 Fn(0xFF) 或 LCtrl(0xE0)；
          2. GPIO 键**至多 1 个**（硬件只有 1 路 P0.6，0 个也合法）；
          3. **Fn 不再要求全盘唯一**：GPIO + 任意多个矩阵键可同时为 Fn，
             按 OR 并行有效（由 cfg 的 key_id=0xFF 自动识别，无需单独配置）；
          4. GPIO 形式的 LCtrl 至多 1 个（在 C2 下自动成立）。
        另给出提示性 warning（不阻止生成）。
        """
        out: List[BoardIssue] = []
        gpio = self.gpio_keys()

        # 1) GPIO 身份
        for c in gpio:
            if c.key_id not in GPIO_ALLOWED_KEY_IDS:
                out.append(BoardIssue(
                    "error", "gpio-not-allowed",
                    f"GPIO 键 0x{c.key_id:02X}（第 {c.row} 行第 {c.col} 列）"
                    f"不是 Fn(0xFF) 或 LCtrl(0xE0)：GPIO 键不经过矩阵键码表，"
                    f"无法改键也不支持第二层。"))
        # 2) GPIO 数量
        if len(gpio) > 1:
            out.append(BoardIssue(
                "error", "gpio-too-many",
                f"GPIO 键有 {len(gpio)} 个，超过硬件上限 1 路（P0.6）："
                f"Fn 与 LCtrl 不可能同在 GPIO，请修正 cfg。"))
        # 3) Fn 多源合法（2026-11-26 新需求）：GPIO + 任意矩阵键可同时为 Fn，
        #    运行时 OR 并行有效；仅提示，不再作为错误阻断。
        fns = self.keys_with_id(FN_KEY_ID)
        if len(fns) > 1:
            where = "、".join(f"r{c.row}c{c.col}" for c in fns)
            out.append(BoardIssue(
                "warning", "fn-multi-source",
                f"Fn(0xFF) 定义了 {len(fns)} 个（{where}）：新架构允许多源 Fn 并行"
                f"（OR），请在方案的「Fn 来源」里确认这些键都已列入。"))
        # 4) GPIO 形式的 LCtrl 唯一
        gpio_lctrl = [c for c in gpio if c.key_id == LCTRL_KEY_ID]
        if len(gpio_lctrl) > 1:
            where = "、".join(f"r{c.row}c{c.col}" for c in gpio_lctrl)
            out.append(BoardIssue(
                "error", "lctrl-gpio-duplicate",
                f"GPIO 形式的 LCtrl 有 {len(gpio_lctrl)} 个（{where}）："
                f"GPIO 键不经过矩阵，必须至多一个。"))

        # -- 提示（不阻止生成） -------------------------------------------
        if gpio_lctrl:
            out.append(BoardIssue(
                "warning", "lctrl-gpio-unsupported",
                "本盘体的 LCtrl 走 GPIO：该键不经过矩阵键码表，"
                "因此**不支持改键与第二层定义**（其余矩阵键不受影响）。"))
        fn_matrix = [c for c in fns if c.is_matrix]
        if fn_matrix:
            where = "、".join(f"0x{c.address:02X}" for c in fn_matrix)
            out.append(BoardIssue(
                "warning", "fn-matrix",
                f"本盘体的 Fn 部分位于矩阵（address={where}），不是独立 GPIO："
                f"第二层需要把矩阵 Fn 并入来源集合才能触发；"
                f"该路径属于门 B 行为层切片 A，固件侧尚未实现。"))
        return out

    # -- 两级检查入口 -------------------------------------------------------
    def structure_issues(self) -> List[BoardIssue]:
        """**加载级**检查：只看矩阵信息是否合规（16×8 范围内、坐标不重复）。

        这是唯一决定「cfg 能否加载显示」的检查；与型号、键宽显示、
        Fn/LCtrl 是否重复定义无关。返回的项都是 error。
        """
        out: List[BoardIssue] = []
        seen = {}
        for c in self.present_keys():
            if c.address is None:
                out.append(BoardIssue(
                    "error", "address-missing",
                    f"键 0x{c.key_id:02X}（第 {c.row} 行第 {c.col} 列）缺少 "
                    f"key_address：每个键都必须给出矩阵坐标或 0xFF(GPIO)。"))
                continue
            if c.address == GPIO_SENTINEL:
                continue
            r, col = (c.address >> 4) & 0x0F, c.address & 0x0F
            if r > 15 or col > 7:
                out.append(BoardIssue(
                    "error", "address-out-of-range",
                    f"键 0x{c.key_id:02X}（第 {c.row} 行第 {c.col} 列）的 "
                    f"key_address=0x{c.address:02X} 超出固件矩阵（row 0–15、col 0–7）。"))
                continue
            if (r, col) in seen:
                other = seen[(r, col)]
                out.append(BoardIssue(
                    "error", "address-duplicate",
                    f"键 0x{c.key_id:02X} 与 0x{other.key_id:02X} 使用了同一个矩阵坐标 "
                    f"r{r}c{col}（key_address=0x{c.address:02X}）：一个矩阵单元只能对应一个键。"))
            else:
                seen[(r, col)] = c
        return out

    def issues(self) -> List[BoardIssue]:
        """全部问题 = 加载级结构问题 + MOD 前设计约束/提示（供检查对话框展示）。"""
        return self.structure_issues() + self.mod_issues()

    def load_errors(self) -> List[BoardIssue]:
        """加载级错误；空 = 该 cfg 可以加载显示。"""
        return list(self.structure_issues())

    def mod_errors(self) -> List[BoardIssue]:
        """执行 MOD 前的阻断项（结构 + 设计约束的所有 error）。"""
        return [i for i in self.issues() if i.level == "error"]

    def errors(self) -> List[BoardIssue]:
        """兼容旧调用：等价于 `mod_errors()`。"""
        return self.mod_errors()

    # -- 序列化（写回 .cfg，便于工具导出/迁移） ---------------------------
    def to_cfg_text(self) -> str:
        def fmt_id(v: Optional[int]) -> str:
            return f"{v:02X}" if v is not None else _EMPTY

        def fmt_addr(v: Optional[int]) -> str:
            return f"{v:02X}" if v is not None else _EMPTY

        def fmt_width(v: Optional[int]) -> str:
            return "00" if (v is None or v == 0) else f"{v:02d}"

        lines: List[str] = []
        lines.append(f"[board_name]")
        lines.append(self.board_name)
        lines.append("")
        lines.append(f"[board_label]")
        lines.append(self.board_label)
        lines.append("")
        lines.append(f"[default_logical_layout_name]")
        lines.append(self.default_logical_layout)
        lines.append("")
        lines.append("[key_id]")
        for row in self.grid:
            lines.append(", ".join(fmt_id(c.key_id) for c in row))
        lines.append("")
        lines.append("[key_address]")
        for row in self.grid:
            lines.append(", ".join(fmt_addr(c.address) for c in row))
        lines.append("")
        lines.append("[key_width]")
        for row in self.grid:
            lines.append(", ".join(fmt_width(c.width) for c in row))
        lines.append("")
        return "\n".join(lines)

    # -- 工厂 ---------------------------------------------------------------
    @classmethod
    def load(cls, path: str) -> "BoardDef":
        return parse_cfg(path)


class BoardCfgError(ValueError):
    """BoardDef 解析/校验错误。"""


# ---------------------------------------------------------------------------
# 解析
# ---------------------------------------------------------------------------

_SECTION_RE = re.compile(r"^\s*\[([^\]]+)\]\s*$")
_SINGLE_VALUE_SECTIONS = {
    "board_name",
    "board_label",
    "default_logical_layout_name",
}


def _strip_comment(line: str) -> str:
    """去掉行内 `#` 注释并返回去掉首尾空白的内容。"""
    return line.split("#", 1)[0].strip()


def _parse_cell(token: str, base: int) -> Optional[int]:
    """解析单个网格单元。' ' / '' → None（空槽）；否则按 base 解析为整数。"""
    t = token.strip()
    if t == "" or t == _EMPTY:
        return None
    try:
        return int(t, base)
    except ValueError:
        # 容错：有的 cfg 可能写成 0x3A
        if t.lower().startswith("0x"):
            return int(t, 16)
        raise BoardCfgError(f"无法解析网格单元：{token!r}")


def _parse_grid_block(lines: List[str], base: int) -> List[List[Optional[int]]]:
    """解析一个网格段（多行，每行逗号分隔）。返回 [row][col] 的 Optional[int]。

    仅收集「去掉注释后非空」的行；纯注释行与空行跳过。
    """
    grid: List[List[Optional[int]]] = []
    for raw in lines:
        content = _strip_comment(raw)
        if content == "":
            continue
        cells = [_parse_cell(tok, base) for tok in content.split(",")]
        grid.append(cells)
    return grid


def parse_cfg(path: str) -> BoardDef:
    """解析 ku1255 风格 .cfg，返回 BoardDef。"""
    try:
        with open(path, "r", encoding="utf-8") as fh:
            raw_lines = fh.readlines()
    except FileNotFoundError as exc:
        raise BoardCfgError(f"找不到 board 定义文件：{path}") from exc

    # 收集各段原始行
    sections: dict = {
        "board_name": [],
        "board_label": [],
        "default_logical_layout_name": [],
        "key_id": [],
        "key_address": [],
        "key_width": [],
    }
    current = None
    for line in raw_lines:
        # 段头检测前先剥掉行尾 `#` 注释（兼容 `[key_id]  # 注释` 这种写法）
        head = line.split("#", 1)[0].rstrip()
        m = _SECTION_RE.match(head)
        if m:
            name = m.group(1).strip()
            if name not in sections:
                raise BoardCfgError(f"未知段：[{name}]（仅支持 {sorted(sections)}）")
            current = name
            continue
        if current is None:
            # 段前的空行/注释忽略
            continue
        sections[current].append(line.rstrip("\n"))

    # 单值段
    def _single(name: str) -> str:
        vals = [_strip_comment(l) for l in sections[name]]
        vals = [v for v in vals if v != ""]
        if not vals:
            raise BoardCfgError(f"段 [{name}] 缺少取值")
        return vals[0]

    board_name = _single("board_name")
    board_label = _single("board_label")
    default_logical_layout = _single("default_logical_layout_name")

    # 三网格
    id_grid = _parse_grid_block(sections["key_id"], 16)
    addr_grid = _parse_grid_block(sections["key_address"], 16)
    width_grid = _parse_grid_block(sections["key_width"], 10)

    # 对齐校验：行数相等
    if not (len(id_grid) == len(addr_grid) == len(width_grid)):
        raise BoardCfgError(
            f"三网格行数不一致：key_id={len(id_grid)} "
            f"key_address={len(addr_grid)} key_width={len(width_grid)}"
        )
    for r in range(len(id_grid)):
        if not (len(id_grid[r]) == len(addr_grid[r]) == len(width_grid[r])):
            raise BoardCfgError(
                f"第 {r} 行三网格列数不一致："
                f"key_id={len(id_grid[r])} "
                f"key_address={len(addr_grid[r])} "
                f"key_width={len(width_grid[r])}"
            )

    # 组装 KeyCell
    grid: List[List[KeyCell]] = []
    for r in range(len(id_grid)):
        row_cells: List[KeyCell] = []
        for c in range(len(id_grid[r])):
            kid = id_grid[r][c]
            addr = addr_grid[r][c]
            width = width_grid[r][c]
            # 空槽：key_id 为空，但**保留 key_width**（空位占据的空白宽度，
            # 用于让渲染布局与物理键盘对齐；address 无意义置 None）。
            if kid is None:
                row_cells.append(KeyCell(row=r, col=c, key_id=None,
                                         address=None, width=width))
            else:
                row_cells.append(KeyCell(row=r, col=c, key_id=kid,
                                         address=addr, width=width or 48))
        grid.append(row_cells)

    board = BoardDef(
        board_name=board_name,
        board_label=board_label,
        default_logical_layout=default_logical_layout,
        grid=grid,
    )
    board.validate()
    return board


def load_board(path: str) -> BoardDef:
    """便捷封装。"""
    return BoardDef.load(path)
