from io import BytesIO

from PIL import Image, ImageDraw

from mnemo.figures import rows as rows_module
from mnemo.figures.rows import MAX_EDGE, figure_rows, fit


def _staff(d: ImageDraw.ImageDraw, top: int, x0: int, x1: int) -> int:
    for k in range(5):
        d.line([(x0, top + 10 * k), (x1, top + 10 * k)], fill=0)
    for x in range(x0 + 30, x1 - 20, 60):
        d.ellipse([x, top + 12, x + 12, top + 22], fill=0)
    return top + 40


def png(width=700, height=None, staves=(), join=(), short=()):
    """staves: top y per staff; join: indexes joined to the staff above by a barline."""
    height = height or (max(staves, default=0) + 120)
    im = Image.new("RGB", (width, height), "white")
    d = ImageDraw.Draw(im)
    bottoms = []
    for i, top in enumerate(staves):
        x1 = int(width * 0.3) if i in short else width - 20
        bottoms.append(_staff(d, top, 10, x1))
        if i in join:
            d.line([(10, bottoms[i - 1]), (10, top)], fill=0)
    buf = BytesIO()
    im.save(buf, format="PNG")
    return buf.getvalue()


def size(data: bytes) -> tuple[int, int]:
    return Image.open(BytesIO(data)).size


def test_single_staff_gives_one_row():
    assert len(figure_rows(png(staves=[40]))) == 1


def test_grand_staff_joined_by_barline_is_one_row():
    assert len(figure_rows(png(staves=[40, 140], join=[1]))) == 1


def test_two_systems_give_two_rows():
    data = png(staves=[40, 140, 300, 400], join=[1, 3])
    assert len(figure_rows(data)) == 2


def test_unjoined_staves_are_cropped_one_staff_each():
    assert len(figure_rows(png(staves=[40, 200, 360]))) == 3


def test_mixed_grouping_falls_back_to_one_staff_each():
    assert len(figure_rows(png(staves=[40, 140, 300], join=[1]))) == 3


def test_short_final_row_found_on_retry():
    assert len(figure_rows(png(staves=[40, 200], short=[1]))) == 2


def test_no_staff_gives_no_rows():
    im = Image.new("RGB", (2000, 900), "white")
    ImageDraw.Draw(im).ellipse([100, 100, 400, 400], fill=0)
    buf = BytesIO()
    im.save(buf, format="PNG")
    assert figure_rows(buf.getvalue()) == []


def test_rows_are_enlarged_but_capped():
    for r in figure_rows(png(width=700, staves=[40])):
        w, h = size(r)
        assert max(w, h) <= MAX_EDGE and w >= 1400


def test_narrow_rows_are_enlarged_three_times():
    (r,) = figure_rows(png(width=300, staves=[40]))
    assert size(r)[0] == 900


def test_fit_scales_down_only():
    big = Image.new("RGB", (3000, 1000), "white")
    buf = BytesIO()
    big.save(buf, format="PNG")
    assert size(fit(buf.getvalue())) == (MAX_EDGE, 523)
    small = png(width=300, staves=[40])
    assert size(fit(small)) == size(small)


def _encode(im: Image.Image, fmt: str) -> bytes:
    buf = BytesIO()
    im.save(buf, format=fmt)
    return buf.getvalue()


def test_palette_cmyk_and_tall_scans_are_handled():
    base = Image.open(BytesIO(png(width=700, staves=[40])))
    palette = _encode(base.convert("P"), "PNG")
    cmyk = _encode(base.convert("CMYK"), "JPEG")
    tall = png(width=1200, height=3000, staves=[100, 900, 1700])
    for data in (palette, cmyk, tall):
        rows = figure_rows(data)
        assert rows and all(max(size(r)) <= MAX_EDGE for r in rows)
    assert len(figure_rows(tall)) == 3


def test_crop_spans_12_half_spaces_above_and_9_below():
    # Staff spacing 10 px, so a half-space is 15 px at 3x; the staff is 8 half-spaces.
    (r,) = figure_rows(png(width=300, height=300, staves=[100]))
    assert abs(size(r)[1] - (12 + 8 + 9) * 15) <= 3


def test_crop_is_clamped_at_the_top_edge():
    (r,) = figure_rows(png(width=300, height=200, staves=[40]))
    assert abs(size(r)[1] - (3 * 80 + 9 * 15)) <= 3


def test_crop_is_clamped_at_the_bottom_edge():
    (r,) = figure_rows(png(width=300, height=140, staves=[80]))
    assert abs(size(r)[1] - (3 * 140 - (3 * 80 - 12 * 15))) <= 3


def test_large_scan_is_enlarged_only_within_the_pixel_budget(monkeypatch):
    seen = []
    longest_runs = rows_module._longest_runs

    def spy(dark):
        seen.append(dark.shape)
        return longest_runs(dark)

    monkeypatch.setattr(rows_module, "_longest_runs", spy)
    rows = figure_rows(png(width=3000, height=4000, staves=[100]))
    (h, w) = seen[0]
    assert len(rows) == 1 and 3000 <= w < 9000 and h * w <= rows_module.MAX_PIXELS * 1.01
    assert max(size(rows[0])) <= MAX_EDGE
