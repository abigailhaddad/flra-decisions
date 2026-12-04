# OCR spot check, 2026-12-04

Five of the 112 OCR'd decisions, spread over 1988 to 2018. For each, page 2 was rendered (pdftoppm), looked at as an image, and compared word by word with tesseract's output for that page (same 300 dpi render and settings as the stored text; the stored text contains the same page). Images and the page's OCR text are in `ocr_spotcheck_images/`. One page per decision, so this is a sample, not a measurement of every page. The PDFs are FLRA's files as fetched by `src/fetch_text.py --pdfs` on 2026-11-16 (the same URLs the OCR run fetched on 2026-12-04).

| id | decision | PDF | words compared | discrepancies |
|---|---|---|---|---|
| a1988 | 33 FLRA 891/892 (`decisions/v33/33-129.html`), typed order, 1988 | `system/files/decisions/33 FLRA 891.pdf` | ~215 | 0 |
| b1990 | 1990 FSIP 089 (`fsip/1990fs_-65`), fax-quality typescript | `fsip/90 FSIP 89.pdf` | ~330 | 2: page number "-2-" read "+2-"; footnote marker "Act,1/" read "Act,4/" |
| c1999 | 1999 FSIP 013 (`fsip/1999fs_-39`), photocopy | `fsip/99 FSIP 13.pdf` | ~265 | 5: page number "-2-" read "~2-"; footnote markers "record.2/" read "4/" and "(SEC).3/" read "2/"; "calls" read "calis"; "FDIC" read "FpbICc" |
| d2004 | 2004 FSIP 001 (`fsip/2004fs_-33`), photocopy | `fsip/04 FSIP 001.pdf` | ~330 | 5: page number "2" dropped; markers "positions.1/" read "¥/" and "workforce.3/" read "2/"; "post-conference" read "post-confterence"; stray "." after "environment" |
| e2018 | 2018 FSIP 060 (`fsip/2018fs_-0`), photocopy with a ruled line across the text | `fsip/FSIP18060.pdf` | ~330 | ~10: page number "2" dropped; footnote mark read "*" twice; "i.e." read "i:e."; stray "~" and "'" ; one line crossed by a scan line is garbled ("statement_of_positions (SOP):-with_rebuttals_due_October_ 12,2018, The Agency") |

Rough error rate: 22 discrepancies in about 1,470 words, 1.5 per 100 counting everything. Counting only running words (not page numbers, footnote numbers, or the struck-through line) it is about 7 in 1,470, 0.5 per 100. Clean typed pages read perfectly; the errors are concentrated in footnote and page numbers, photocopy noise and ruled lines. Treat OCR digits in footnote markers and case-number lines as unreliable: 16 of the 108 FSIP texts do not contain their own case number in the strict check (e.g. "Case No. $2 FSIP i109" for 92 FSIP 109), against 3 of 10,000+ other texts.

The case number line of 90 FSIP 89 is smudged on the scan itself (page 1 reads "90 FSIP 8?"); the PDF is the right decision by its parties and subject. Two OCR'd FSIP texts (1992fs_-67, 1990fs_-65) have no case number the loose check can find; 1990fs_-65 was checked by eye as above. In 9 groups (20 rows) different rows carry word-for-word the same text because FLRA's listing points them at identical PDFs (for example 1992 FSIP 248 and 1988 FSIP 248); that is how the source is, not an OCR duplication.
