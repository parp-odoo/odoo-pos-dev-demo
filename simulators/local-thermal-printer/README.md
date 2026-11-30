# Local thermal printer simulator

A fake 80 mm network receipt printer. It listens on port **9100** (like a real printer), takes raw
ESC/POS, and shows each receipt as an image on a web page instead of printing it.
The newest receipt is at the top.

Needs Python 3.9+ with `Pillow` and `qrcode` (both in the repository's `requirements.txt`). Without
`qrcode`, QR codes are drawn as a placeholder box.

## Run

```bash
python3 server.py                 # --port 9100 --host 0.0.0.0 --keep 200 --quiet
```

Open http://127.0.0.1:9100/ to see the receipts. **Test print** prints a sample receipt.

## Send print jobs

The same port accepts both protocols. A connection that starts with an HTTP verb is handled as HTTP.
Any other connection is a raw print job.

```bash
# raw TCP, like an IoT box / CUPS socket:// / python-escpos Network printer
printf '\x1b@Hello printer\n\n\x1dV\x00' | nc -q1 127.0.0.1 9100

# HTTP: the body is raw ESC/POS
curl --data-binary @job.bin http://127.0.0.1:9100/
```

A raw job ends when the client closes the connection or stops sending for `--idle-timeout` seconds
(default 1.5). Each paper cut (`GS V`, `ESC i`, `ESC m`) starts a new receipt. A job that ends without
a cut is tagged `no cut`. Real-time status requests (`DLE EOT`) get the answer "online, no error".

## Supported ESC/POS

- Text: alignment, bold, underline, reverse, font A/B, `ESC !` / `GS !` character sizes, code pages
  (`ESC t`), feeds (`ESC d`, `ESC J`)
- Images: `GS v 0` raster, `GS ( L` / `GS 8 L` graphics, `ESC *` column bit images
- `GS ( k` QR codes. `GS k` barcodes are drawn with their text, but the bars can't be scanned.
- The cash drawer pulse (`ESC p`) is shown as a tag on the receipt.

Other commands are skipped.

## Storage and API

Each receipt is saved in `receipts/` as `NNNNNN.png` (the image), `.bin` (the raw bytes of that receipt)
and `.json` (metadata). Receipts are kept across restarts. Only the last `--keep` receipts are kept.

| Route | |
|---|---|
| `GET /` | Receipt page |
| `GET /api/receipts?after=<id>` | Receipts newer than `id`, newest first |
| `GET /receipts/<id>.png` / `.bin` | Receipt image / raw bytes |
| `POST /` or `/print` | Print the request body |
| `POST /api/test` | Print the sample receipt |
| `POST /api/clear` or `DELETE /api/receipts` | Delete all receipts |
