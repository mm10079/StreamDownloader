"""進度列不可超出視窗寬度：寬度不明確的字元（Ⅳ 等）在中日文終端機顯示為 2 格"""
import io

import pytest
from rich.console import Console
from rich.progress import BarColumn, MofNCompleteColumn, Progress, SpinnerColumn, TimeElapsedColumn, TimeRemainingColumn
from rich.text import Text

from streamdl.utils.console import SafeDescriptionColumn, display_width, truncate_display

TITLE = ("[green][Processing]KAMITSUBAKI WARS 2026 神椿後楽園戦線 at Kanadevia Hall [DAY-1] "
         "理芽 4th ONE-MAN LIVE 「NEUROMANCE Ⅳ」（定点） アーカイブ")


def test_display_width_counts_ambiguous_as_double():
    assert display_width("abc") == 3
    assert display_width("理芽") == 4
    assert display_width("Ⅳ…") == 4


def test_truncate_display():
    assert truncate_display(Text("short"), 10).plain == "short"
    cut = truncate_display(Text("ⅣⅣⅣⅣⅣⅣ"), 9)
    assert cut.plain.endswith("...") and display_width(cut.plain) <= 9


@pytest.mark.parametrize("width", [60, 80, 120, 200])
def test_progress_line_fits_terminal(width):
    console = Console(file=io.StringIO(), width=width, force_terminal=True, color_system=None,
                      legacy_windows=False)
    progress = Progress(SpinnerColumn("line"), SafeDescriptionColumn(console), BarColumn(bar_width=32),
                        MofNCompleteColumn(), TimeElapsedColumn(), TimeRemainingColumn(), console=console)
    progress.add_task(TITLE, total=123433, completed=2526)
    console.print(progress.get_renderable())
    line = next(l for l in console.file.getvalue().splitlines() if l.strip())
    # 進度條符號實際顯示為 1 格，其餘字元以保守寬度計算
    assert display_width(line.translate(str.maketrans("━╸╺", "   "))) <= width
