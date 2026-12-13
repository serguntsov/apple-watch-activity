#!/usr/bin/env python3
import ast
import io
import re
import sys
import tokenize
from pathlib import Path
from typing import Final

# Ключи трекеров группы: номер задачи в комментарии переживёт и задачу, и трекер
KEYS: Final[str] = r"USMP|HUBAIM|MEFSITE|OPSCUR"
PROCESS: Final[re.Pattern[str]] = re.compile(
    rf"\bUS\.\d|\bOQ-\d+|\b(?:{KEYS})-\d+|\bспек[аеиу]?\b|спецификац|\bаналитик"
    r"|confluence|\bjira\b|\bтикет|сгенерирован[оа]\b|автогенер|кодинг-агент"
    r"|по просьбе|как договорились|см\. док",
    re.IGNORECASE,
)


def findings(path: Path) -> list[str]:
    """Комментарии и докстринги файла, которые говорят про процесс, а не про код"""

    text: str = path.read_text(encoding="utf-8")
    hits: list[str] = [
        f"{path}:{token.start[0]}: {token.string.strip()}"
        for token in tokenize.generate_tokens(io.StringIO(text).readline)
        if token.type == tokenize.COMMENT and PROCESS.search(token.string)
    ]
    for node in ast.walk(ast.parse(text)):
        if not isinstance(
            node,
            ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef,
        ):
            continue
        docstring: str | None = ast.get_docstring(node, clean=False)
        if docstring and (found := PROCESS.search(docstring)):
            hits.append(f"{path}:{node.body[0].lineno}: докстринг «{found.group(0)}»")
    return hits


def main(paths: list[str]) -> int:
    """Код выхода 1, если хоть один файл говорит про процесс"""

    hits: list[str] = [hit for path in paths for hit in findings(Path(path))]
    if hits:
        sys.stdout.write("\n".join(hits) + "\n")
    return 1 if hits else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
