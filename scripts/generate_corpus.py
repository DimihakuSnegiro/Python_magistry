import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = (
    "from typing import Iterable\n\n"
    "def describe(values: Iterable[int]) -> str:\n"
    "    return ', '.join(str(value) for value in values)\n\n"
)
SOLUTIONS = [
    (
        "Сумма квадратов неотрицательных чисел",
        "def solve(values):\n    return sum(x * x for x in values if x >= 0)\n",
        "def solve(values):\n    total = 0\n    for value in values:\n"
        "        if value >= 0:\n            total += value ** 2\n    return total\n",
    ),
    (
        "Количество положительных чисел",
        "def solve(values):\n    count = 0\n    for x in values:\n"
        "        if x > 0:\n            count += 1\n    return count\n",
        "def solve(values):\n    return sum(x > 0 for x in values)\n",
    ),
    (
        "Максимальное абсолютное значение",
        "def solve(values):\n    return max((abs(x) for x in values), default=0)\n",
        "def solve(values):\n    best = 0\n    for value in values:\n"
        "        if abs(value) > best:\n            best = abs(value)\n    return best\n",
    ),
    (
        "Произведение ненулевых чисел",
        "def solve(values):\n    result = 1\n    for x in values:\n"
        "        if x != 0:\n            result *= x\n    return result\n",
        "def solve(values):\n    import math\n    return math.prod(x for x in values if x)\n",
    ),
    (
        "Число различных значений",
        "def solve(values):\n    return len(set(values))\n",
        "def solve(values):\n    seen = []\n    for x in values:\n"
        "        if x not in seen:\n            seen.append(x)\n    return len(seen)\n",
    ),
    (
        "Сумма положительных чисел",
        "def solve(values):\n    return sum(x for x in values if x > 0)\n",
        "def solve(values):\n    return sum(x for x in values if x >= 0)\n",
    ),
]


def write_jsonl(path, rows):
    path.write_text(
        "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows),
        encoding="utf-8",
    )


def main():
    target = ROOT / "data/lab2"
    target.mkdir(parents=True, exist_ok=True)
    submissions, origins, pairs, assignments = [], [], [], []
    for number, (title, base, independent) in enumerate(SOLUTIONS, 1):
        prefix = f"task-{number:02}"
        split = "tune" if number <= 3 else "evaluation"
        variants = {
            "base": TEMPLATE + base,
            "copy": TEMPLATE + base,
            "formatted": TEMPLATE + base.replace("    ", "  ").replace("\n", "\n\n"),
            "renamed": TEMPLATE
            + re.sub(
                r"\bx\b",
                "item",
                base.replace("values", "items").replace("result", "total"),
            ),
            "independent": TEMPLATE + independent,
            "template": TEMPLATE,
            "template_formatted_a": TEMPLATE.replace("values", "items").replace(
                "value", "item"
            )
            + "first = 1\n",
            "template_formatted_b": TEMPLATE.replace("values", "items").replace(
                "value", "item"
            )
            + "second = 2\n",
            "syntax": TEMPLATE + base.replace(":\n", "\n", 1),
            "empty": "",
        }
        assignments.append(
            {
                "assignment_id": prefix,
                "allowed_template": TEMPLATE,
                "requirements": [title],
            }
        )
        for variant, code in variants.items():
            submission_id = f"{prefix}-{variant}"
            submissions.append(
                {
                    "schema_version": 1,
                    "submission_id": submission_id,
                    "student_id": f"student-{number:02}-{variant}",
                    "assignment_id": prefix,
                    "submitted_at": "2026-12-14T12:00:00+03:00",
                    "text": title,
                    "code": code,
                    "template_id": "lab2-template" if code else None,
                    "ai_declaration": {
                        "used": False,
                        "verified_by_student": True,
                        "tool": None,
                        "purpose": None,
                    },
                }
            )
            derived = variant in {"copy", "formatted", "renamed", "syntax"}
            origins.append(
                {
                    "submission_id": submission_id,
                    "assignment_id": prefix,
                    "family_id": prefix
                    if derived or variant == "base"
                    else f"{prefix}-{variant}",
                    "split": split,
                    "parent_id": f"{prefix}-base" if derived else None,
                    "variant": variant,
                    "source": "Синтетический учебный пример scripts/generate_corpus.py",
                    "transformation": {
                        "base": "Исходное решение",
                        "copy": "Точная копия исходного решения",
                        "formatted": "Изменены отступы и пустые строки решения",
                        "renamed": "Последовательное переименование идентификаторов решения",
                        "independent": "Отдельно написанное решение без преобразования base",
                        "template": "Только разрешённый шаблон задания",
                        "template_formatted_a": "В шаблоне переименованы идентификаторы; добавлено first = 1",
                        "template_formatted_b": "В шаблоне переименованы идентификаторы; добавлено second = 2",
                        "syntax": "Удалено двоеточие первой функции решения",
                        "empty": "Отсутствует код, сохранено текстовое объяснение",
                    }[variant],
                }
            )
        for left, right, related, template_only in [
            ("base", "copy", True, False),
            ("base", "formatted", True, False),
            ("base", "renamed", True, False),
            ("copy", "renamed", True, False),
            ("base", "independent", False, False),
            ("copy", "independent", False, False),
            ("base", "template", False, True),
            ("independent", "template", False, True),
            ("base", "syntax", True, False),
            ("template", "empty", False, True),
            ("template_formatted_a", "template_formatted_b", False, True),
        ]:
            pairs.append(
                {
                    "left_id": f"{prefix}-{left}",
                    "right_id": f"{prefix}-{right}",
                    "derivation_relation": related,
                    "template_only": template_only,
                    "split": split,
                }
            )
    write_jsonl(target / "submissions.jsonl", submissions)
    write_jsonl(target / "origins.jsonl", origins)
    write_jsonl(target / "pairs.jsonl", pairs)
    (target / "assignments.json").write_text(
        json.dumps(assignments, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    (target / "template_extra.txt").write_text(
        TEMPLATE.replace("values", "items").replace("value", "item"),
        encoding="utf-8",
    )
    print(f"Сохранены {len(submissions)} сдач и {len(pairs)} пар")


if __name__ == "__main__":
    main()
