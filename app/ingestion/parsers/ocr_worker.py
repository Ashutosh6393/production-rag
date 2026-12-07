import math
import sys

import pymupdf


def main() -> None:
    source, page_index, language, tessdata = sys.argv[1:]
    with pymupdf.open(source) as document:
        page = document[int(page_index)]
        # The source can change after the parent checks its size.
        pixels = math.ceil(page.rect.width * 150 / 72) * math.ceil(page.rect.height * 150 / 72)
        if pixels <= 0 or pixels > 20_000_000:
            raise ValueError("Page exceeds the recognition size limit.")
        textpage = page.get_textpage_ocr(language=language, dpi=150, full=True, tessdata=tessdata or None)
        text = page.get_text("text", textpage=textpage)
        sys.stdout.buffer.write(text.encode("utf-8"))


if __name__ == "__main__":
    main()
