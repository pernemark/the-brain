# Recorded Tika answers (synthetic)

Each `*.xhtml` is what `apache/tika:4.3.0`, run with `scripts/dev/tika/tika-config.json`, answered to
`PUT /tika/xml` for a **synthetic** document: invented words only, addresses under `example.org`, no
real company data and no document from anywhere else.

- `pdf`, `docx`, `pptx`, `odt`, `rtf`, `eml`: the documents `tests/extraction/tika_inputs.py` builds.
- `ppt`, `odp`: that module's `.pptx`, converted with a local headless LibreOffice
  (`soffice --headless --convert-to ppt|odp`); the binary files are not committed.
- `ppt_master`, `ppt_footer`, `ppt_chart`: `master_deck`, `footer_deck` and
  `chart_before_picture_deck` of `tests/extraction/slide_inputs.py`, converted to `.ppt` the same
  way (M07-20).

To record them again, send each input to the stand-in (`scripts/dev/test-services.sh`) with its media
type as `Content-Type` and `Accept: text/xml`, and write the body unchanged.
