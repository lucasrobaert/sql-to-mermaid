import re
import sys
from pathlib import Path

IDENT = r'(?:\[[^\]]+\]|"[^"]+"|`[^`]+`|[A-Za-z_][\w$]*)'

def strip_identifier(name: str) -> str:
    parts = []
    for p in re.split(r'\.', name.strip()):
        p = p.strip()
        if (p.startswith('[') and p.endswith(']')) or \
           (p.startswith('"') and p.endswith('"')) or \
           (p.startswith('`') and p.endswith('`')):
            p = p[1:-1]
        parts.append(p)
    return "_".join(parts)

def remove_comments(sql: str) -> str:
    sql = re.sub(r'/\*.*?\*/', '', sql, flags=re.S)
    sql = re.sub(r'--[^\n\r]*', '', sql)
    return sql

def extract_create_tables(sql: str):
    pattern = re.compile(
        rf'\bCREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?(?P<name>{IDENT}(?:\s*\.\s*{IDENT})*)\s*\(',
        re.I
    )

    result = []
    pos = 0

    while True:
        m = pattern.search(sql, pos)
        if not m:
            break

        table_name = m.group('name')
        open_paren = m.end() - 1

        depth = 0
        in_single = False
        in_double = False
        in_bracket = False
        in_backtick = False
        i = open_paren

        while i < len(sql):
            ch = sql[i]
            nxt = sql[i + 1] if i + 1 < len(sql) else ''

            if in_single:
                if ch == "'" and nxt == "'":
                    i += 2
                    continue
                if ch == "'":
                    in_single = False
            elif in_double:
                if ch == '"' and nxt == '"':
                    i += 2
                    continue
                if ch == '"':
                    in_double = False
            elif in_bracket:
                if ch == ']':
                    in_bracket = False
            elif in_backtick:
                if ch == '`':
                    in_backtick = False
            else:
                if ch == "'":
                    in_single = True
                elif ch == '"':
                    in_double = True
                elif ch == '[':
                    in_bracket = True
                elif ch == '`':
                    in_backtick = True
                elif ch == '(':
                    depth += 1
                elif ch == ')':
                    depth -= 1
                    if depth == 0:
                        body = sql[open_paren + 1:i]
                        result.append((table_name, body))
                        pos = i + 1
                        break

            i += 1
        else:
            raise ValueError(f"CREATE TABLE sem fechamento de parênteses: {table_name}")

    return result

def split_top_level(text: str):
    parts = []
    start = 0
    depth = 0
    in_single = in_double = in_bracket = in_backtick = False
    i = 0

    while i < len(text):
        ch = text[i]
        nxt = text[i + 1] if i + 1 < len(text) else ''

        if in_single:
            if ch == "'" and nxt == "'":
                i += 2
                continue
            if ch == "'":
                in_single = False
        elif in_double:
            if ch == '"' and nxt == '"':
                i += 2
                continue
            if ch == '"':
                in_double = False
        elif in_bracket:
            if ch == ']':
                in_bracket = False
        elif in_backtick:
            if ch == '`':
                in_backtick = False
        else:
            if ch == "'":
                in_single = True
            elif ch == '"':
                in_double = True
            elif ch == '[':
                in_bracket = True
            elif ch == '`':
                in_backtick = True
            elif ch == '(':
                depth += 1
            elif ch == ')':
                depth -= 1
            elif ch == ',' and depth == 0:
                parts.append(text[start:i].strip())
                start = i + 1
        i += 1

    tail = text[start:].strip()
    if tail:
        parts.append(tail)
    return parts

def parse_identifier_prefix(text: str):
    text = text.lstrip()
    patterns = [
        r'^\[([^\]]+)\]',
        r'^"([^"]+)"',
        r'^`([^`]+)`',
        r'^([A-Za-z_][\w$]*)',
    ]
    for p in patterns:
        m = re.match(p, text)
        if m:
            return m.group(1), text[m.end():].lstrip()
    return None, text

def parse_type_and_constraints(rest: str):
    constraint_re = re.compile(
        r'\s+(?=(?:CONSTRAINT\b|PRIMARY\s+KEY\b|FOREIGN\s+KEY\b|REFERENCES\b|'
        r'NOT\s+NULL\b|NULL\b|UNIQUE\b|CHECK\b|DEFAULT\b|COLLATE\b|GENERATED\b|'
        r'IDENTITY\b|AUTO_INCREMENT\b))',
        re.I,
    )
    m = constraint_re.search(rest)
    if m:
        return rest[:m.start()].strip(), rest[m.end():].strip()
    return rest.strip(), ''

def parse_column_list(expr: str):
    return [
        strip_identifier(x.strip())
        for x in split_top_level(expr)
        if x.strip()
    ]

def parse_schema(sql: str):
    sql = remove_comments(sql)
    tables = {}
    relationships = []

    for raw_table_name, body in extract_create_tables(sql):
        table = strip_identifier(re.sub(r'\s*\.\s*', '.', raw_table_name))
        tables.setdefault(table, [])

        table_pk_cols = set()
        table_fk_defs = []

        for item in split_top_level(body):
            if not item:
                continue

            without_constraint = re.sub(
                rf'^\s*CONSTRAINT\s+{IDENT}\s+',
                '',
                item,
                flags=re.I
            )

            pk = re.match(r'^\s*PRIMARY\s+KEY\s*\((.*?)\)', without_constraint, re.I | re.S)
            if pk:
                table_pk_cols.update(parse_column_list(pk.group(1)))
                continue

            fk = re.match(
                rf'^\s*FOREIGN\s+KEY\s*\((.*?)\)\s*REFERENCES\s+'
                rf'(?P<target>{IDENT}(?:\s*\.\s*{IDENT})*)\s*\((.*?)\)',
                without_constraint,
                re.I | re.S,
            )
            if fk:
                from_cols = parse_column_list(fk.group(1))
                target_table = strip_identifier(re.sub(r'\s*\.\s*', '.', fk.group('target')))
                to_cols = parse_column_list(fk.group(3))
                for a, b in zip(from_cols, to_cols):
                    table_fk_defs.append((a, target_table, b))
                continue

            if re.match(r'^\s*(UNIQUE|CHECK|EXCLUDE)\b', without_constraint, re.I):
                continue

            col_name, rest = parse_identifier_prefix(item)
            if not col_name:
                continue

            col_name = strip_identifier(col_name)
            col_type, constraints = parse_type_and_constraints(rest)
            if not col_type:
                continue

            is_pk = bool(re.search(r'\bPRIMARY\s+KEY\b', constraints, re.I))
            is_unique = bool(re.search(r'\bUNIQUE\b', constraints, re.I))
            is_fk = False

            inline_ref = re.search(
                rf'\bREFERENCES\s+(?P<target>{IDENT}(?:\s*\.\s*{IDENT})*)\s*\((.*?)\)',
                constraints,
                re.I | re.S,
            )
            if inline_ref:
                target_table = strip_identifier(re.sub(r'\s*\.\s*', '.', inline_ref.group('target')))
                target_cols = parse_column_list(inline_ref.group(2))
                if target_cols:
                    relationships.append((table, col_name, target_table, target_cols[0]))
                    is_fk = True

            tables[table].append({
                'name': col_name,
                'type': col_type,
                'pk': is_pk,
                'fk': is_fk,
                'unique': is_unique,
            })

        for col in tables[table]:
            if col['name'] in table_pk_cols:
                col['pk'] = True

        for from_col, target_table, target_col in table_fk_defs:
            relationships.append((table, from_col, target_table, target_col))
            for col in tables[table]:
                if col['name'] == from_col:
                    col['fk'] = True
                    break

    # ALTER TABLE ... ADD ... FOREIGN KEY
    alter_fk = re.compile(
        rf'\bALTER\s+TABLE\s+(?P<table>{IDENT}(?:\s*\.\s*{IDENT})*)\s+'
        rf'(?:ADD\s+)?(?:CONSTRAINT\s+{IDENT}\s+)?'
        rf'FOREIGN\s+KEY\s*\((?P<from>.*?)\)\s+REFERENCES\s+'
        rf'(?P<target>{IDENT}(?:\s*\.\s*{IDENT})*)\s*\((?P<to>.*?)\)',
        re.I | re.S
    )
    for m in alter_fk.finditer(sql):
        table = strip_identifier(re.sub(r'\s*\.\s*', '.', m.group('table')))
        target = strip_identifier(re.sub(r'\s*\.\s*', '.', m.group('target')))
        from_cols = parse_column_list(m.group('from'))
        to_cols = parse_column_list(m.group('to'))
        for a, b in zip(from_cols, to_cols):
            relationships.append((table, a, target, b))
            for col in tables.get(table, []):
                if col['name'] == a:
                    col['fk'] = True

    return tables, relationships

def mermaid_safe_type(sql_type: str) -> str:
    value = sql_type.strip()
    value = re.sub(r'\s+', '_', value)
    value = re.sub(r'[^A-Za-z0-9_\-\[\]]', '_', value)
    value = re.sub(r'_+', '_', value).strip('_')
    return value or 'unknown'

def mermaid_safe_name(name: str) -> str:
    return re.sub(r'[^A-Za-z0-9_]', '_', name)

def generate_mermaid(tables, relationships):
    lines = ['erDiagram']

    for table, columns in tables.items():
        t = mermaid_safe_name(table)
        lines.append(f'    {t} {{')
        for col in columns:
            keys = []
            if col['pk']:
                keys.append('PK')
            if col['fk']:
                keys.append('FK')
            if col['unique']:
                keys.append('UK')
            suffix = f" {','.join(keys)}" if keys else ''
            lines.append(
                f"        {mermaid_safe_type(col['type'])} "
                f"{mermaid_safe_name(col['name'])}{suffix}"
            )
        lines.append('    }')
        lines.append('')

    seen = set()
    for from_table, from_col, to_table, to_col in relationships:
        key = (from_table, from_col, to_table, to_col)
        if key in seen:
            continue
        seen.add(key)
        lines.append(
            f'    {mermaid_safe_name(to_table)} ||--o{{ '
            f'{mermaid_safe_name(from_table)} : "{from_col}"'
        )

    return '\n'.join(lines).rstrip()

def generate_markdown(mermaid: str, source: Path):
    return (
        '# Entity Relationship Diagram\n\n'
        f'Gerado a partir de `{source.name}`.\n\n'
        '```mermaid\n'
        f'{mermaid}\n'
        '```\n'
    )

def main():
    if len(sys.argv) < 2:
        print('Uso: python sql_to_mermaid.py schema.sql [saida.md]')
        raise SystemExit(1)

    source = Path(sys.argv[1])
    output = Path(sys.argv[2]) if len(sys.argv) > 2 else source.with_suffix('.md')

    if not source.exists():
        print(f'Arquivo não encontrado: {source}')
        raise SystemExit(1)

    sql = source.read_text(encoding='utf-8-sig')
    tables, relationships = parse_schema(sql)

    if not tables:
        print('Nenhum CREATE TABLE encontrado.')
        raise SystemExit(1)

    mermaid = generate_mermaid(tables, relationships)
    output.write_text(generate_markdown(mermaid, source), encoding='utf-8')

    print(f'OK: {output}')
    print(f'Tabelas: {len(tables)}')
    print(f'Relacionamentos: {len(set(relationships))}')

if __name__ == '__main__':
    main()