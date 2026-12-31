"""版面計算（與畫面元件無關，方便測試）"""
from typing import Callable, Sequence

ELLIPSIS = "…"


def ellipsize(text: str, width: float, measure: Callable[[str], float]) -> str:
    """放得下時原樣回傳；放不下時保留開頭並以「…」結尾"""
    if measure(text) <= width:
        return text
    low, high = 0, len(text)
    while low < high:
        mid = (low + high + 1) // 2
        if measure(text[:mid].rstrip() + ELLIPSIS) <= width:
            low = mid
        else:
            high = mid - 1
    return text[:low].rstrip() + ELLIPSIS


def fit_widths(naturals: Sequence[int], available: int) -> list[int]:
    """標籤卡寬度：全部放得下時用原寬；放不下時用完可用寬度，只縮最寬的那幾個（短名稱保持完整）"""
    if sum(naturals) <= available:
        return list(naturals)
    remaining, count = max(available, 0), len(naturals)
    cap = 0
    for width in sorted(naturals):
        if width * count <= remaining:
            remaining -= width
            count -= 1
        else:
            cap = remaining // count
            break
    widths = [min(w, cap) for w in naturals]
    spare = max(available, 0) - sum(widths)         # 整數除法的餘數分給被縮短的標籤
    for i, natural in enumerate(naturals):
        if spare > 0 and widths[i] < natural:
            widths[i] += 1
            spare -= 1
    return widths
