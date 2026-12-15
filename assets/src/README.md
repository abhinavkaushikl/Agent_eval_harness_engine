# Banner source

Regenerates `../banner-dark.svg`, `../banner-light.svg`, `../footer-dark.svg` and
`../footer-light.svg`. Text is drawn as glyph outlines (HarfBuzz and fontTools), so the SVGs
need no installed fonts to display correctly anywhere.

```bash
pip install uharfbuzz fonttools
npm install
python3 make_banner.py ..
python3 make_footer.py ..
```

`FONTSOURCE_DIR` defaults to `./node_modules/@fontsource`.

The result panel in the banner is a real run: 5 of 6 passed, Wilson 95% interval
[43.6, 97.0], from `examples/testcases-running/test1/.evalloop/summary.md`. Edit `PASS_PCT`, `LO`
and `HI` at the top of `make_banner.py` if you want it to show a different run.
