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

## Odoo ePOS printer (Epson ePOS-Print)

The server also answers `POST /cgi-bin/epos/service.cgi?devid=local_printer`, which is where Odoo's
**ePoS** printer type (`EpsonPrinter` in `point_of_sale`) sends its jobs. The request is SOAP XML with an
`<epos-print>` element. POS receipts arrive as an `<image>` that is already rasterized, followed by a `<cut>`.
Each print appears on the same page, at the top, tagged `ePOS`. **Show raw bytes** shows the XML.

- Supported elements: `<image>`, `<text>` (align, em, ul, reverse, dw/dh, width/height), `<feed>`,
  `<cut>` and `<pulse>`. Other elements are skipped and named in a tag on the receipt.
- Response: `<response success="true" code="" status="2">`. A `devid` other than `local_printer` gets
  `DeviceNotFound`, and a body that isn't ePOS XML gets `SchemaError`.

In Odoo, create a POS printer with:

| Field | Value |
| --- | --- |
| Printer Type | ePoS |
| Printer IP Address | `127.0.0.1:9100` |
| Use Local Network Access | checked. Without it, Odoo calls the printer over `https://`, which this server doesn't serve. |

To use the plain address `127.0.0.1` (port 80), also listen on port 80:
`sudo python3 server.py --epos-port 80`.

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
| `POST /cgi-bin/epos/service.cgi?devid=local_printer` | Print ePOS-Print XML, answer like an Epson printer |
| `POST /api/test` | Print the sample receipt |
| `POST /api/clear` or `DELETE /api/receipts` | Delete all receipts |
