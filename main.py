import argparse
import re
from collections import defaultdict
from pathlib import Path

IDENT = r'(?:\[[^\]]+\]|"[^"]+"|`[^`]+`|[A-Za-z_][\w$]*)'


def unquote_identifier(value: str) -> str:
    value = value.strip()
    if ((value.startswith('[') and value.endswith(']')) or
        (value.startswith('"') and value.endswith('"')) or
        (value.startswith('`') and value.endswith('`'))):
        return value[1:-1]
    return value


def identifier_parts(name: str):
    return [unquote_identifier(p) for p in re.split(r'\s*\.\s*', name.strip())]


def normalized_table_name(name: str) -> str:
    return '_'.join(identifier_parts(name))


def schema_and_table(name: str):
    parts = identifier_parts(name)
    if len(parts) >= 2:
        return parts[-2], parts[-1]
    return 'default', parts[-1]


def strip_identifier(name: str) -> str:
    return normalized_table_name(name)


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
        in_single = in_double = in_bracket = in_backtick = False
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
                        result.append((table_name, sql[open_paren + 1:i]))
                        pos = i + 1
                        break
            i += 1
        else:
            raise ValueError(f'CREATE TABLE sem fechamento de parênteses: {table_name}')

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
    patterns = [r'^\[([^\]]+)\]', r'^"([^"]+)"', r'^`([^`]+)`', r'^([A-Za-z_][\w$]*)']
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
    return (rest[:m.start()].strip(), rest[m.end():].strip()) if m else (rest.strip(), '')


def parse_column_list(expr: str):
    return [strip_identifier(x.strip()) for x in split_top_level(expr) if x.strip()]


def parse_schema(sql: str):
    sql = remove_comments(sql)
    tables = {}
    table_meta = {}
    relationships = []

    for raw_table_name, body in extract_create_tables(sql):
        table = normalized_table_name(raw_table_name)
        schema, short_name = schema_and_table(raw_table_name)
        tables.setdefault(table, [])
        table_meta[table] = {'schema': schema, 'name': short_name, 'qualified': '.'.join(identifier_parts(raw_table_name))}

        table_pk_cols = set()
        table_fk_defs = []

        for item in split_top_level(body):
            if not item:
                continue

            without_constraint = re.sub(rf'^\s*CONSTRAINT\s+{IDENT}\s+', '', item, flags=re.I)

            pk = re.match(r'^\s*PRIMARY\s+KEY\s*\((.*?)\)', without_constraint, re.I | re.S)
            if pk:
                table_pk_cols.update(parse_column_list(pk.group(1)))
                continue

            fk = re.match(
                rf'^\s*FOREIGN\s+KEY\s*\((.*?)\)\s*REFERENCES\s+'
                rf'(?P<target>{IDENT}(?:\s*\.\s*{IDENT})*)\s*\((.*?)\)',
                without_constraint, re.I | re.S,
            )
            if fk:
                from_cols = parse_column_list(fk.group(1))
                target_table = normalized_table_name(fk.group('target'))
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
                constraints, re.I | re.S,
            )
            if inline_ref:
                target_table = normalized_table_name(inline_ref.group('target'))
                target_cols = parse_column_list(inline_ref.group(2))
                if target_cols:
                    relationships.append((table, col_name, target_table, target_cols[0]))
                    is_fk = True

            tables[table].append({'name': col_name, 'type': col_type, 'pk': is_pk, 'fk': is_fk, 'unique': is_unique})

        for col in tables[table]:
            if col['name'] in table_pk_cols:
                col['pk'] = True

        for from_col, target_table, target_col in table_fk_defs:
            relationships.append((table, from_col, target_table, target_col))
            for col in tables[table]:
                if col['name'] == from_col:
                    col['fk'] = True
                    break

    alter_fk = re.compile(
        rf'\bALTER\s+TABLE\s+(?P<table>{IDENT}(?:\s*\.\s*{IDENT})*)\s+'
        rf'(?:ADD\s+)?(?:CONSTRAINT\s+{IDENT}\s+)?FOREIGN\s+KEY\s*\((?P<from>.*?)\)\s+REFERENCES\s+'
        rf'(?P<target>{IDENT}(?:\s*\.\s*{IDENT})*)\s*\((?P<to>.*?)\)',
        re.I | re.S,
    )
    for m in alter_fk.finditer(sql):
        table = normalized_table_name(m.group('table'))
        target = normalized_table_name(m.group('target'))
        from_cols = parse_column_list(m.group('from'))
        to_cols = parse_column_list(m.group('to'))
        for a, b in zip(from_cols, to_cols):
            relationships.append((table, a, target, b))
            for col in tables.get(table, []):
                if col['name'] == a:
                    col['fk'] = True

    return tables, list(dict.fromkeys(relationships)), table_meta


def mermaid_safe_type(sql_type: str) -> str:
    value = re.sub(r'\s+', '_', sql_type.strip())
    value = re.sub(r'[^A-Za-z0-9_\-\[\]]', '_', value)
    return re.sub(r'_+', '_', value).strip('_') or 'unknown'


def mermaid_safe_name(name: str) -> str:
    return re.sub(r'[^A-Za-z0-9_]', '_', name)


def generate_mermaid(tables, relationships):
    lines = ['erDiagram']

    for table, columns in tables.items():
        lines.append(f'    {mermaid_safe_name(table)} {{')
        for col in columns:
            keys = []
            if col['pk']:
                keys.append('PK')
            if col['fk']:
                keys.append('FK')
            if col['unique']:
                keys.append('UK')
            suffix = f" {','.join(keys)}" if keys else ''
            lines.append(f"        {mermaid_safe_type(col['type'])} {mermaid_safe_name(col['name'])}{suffix}")
        lines.append('    }')
        lines.append('')

    for from_table, from_col, to_table, _ in relationships:
        lines.append(f'    {mermaid_safe_name(to_table)} ||--o{{ {mermaid_safe_name(from_table)} : "{from_col}"')

    return '\n'.join(lines).rstrip()


def generate_markdown(mermaid: str, source: Path, title='Entity Relationship Diagram'):
    return f'# {title}\n\nGerado a partir de `{source.name}`.\n\n```mermaid\n{mermaid}\n```\n'


def safe_filename(name: str) -> str:
    value = re.sub(r'[^A-Za-z0-9_.-]+', '-', name).strip('-').lower()
    return value or 'default'


def split_by_schema(tables, relationships, table_meta, source: Path, output_dir: Path):
    output_dir.mkdir(parents=True, exist_ok=True)
    schemas = defaultdict(list)
    for table in tables:
        schemas[table_meta[table]['schema']].append(table)

    generated = []
    for schema in sorted(schemas, key=str.lower):
        table_names = set(schemas[schema])
        schema_tables = {t: tables[t] for t in schemas[schema]}
        internal = [r for r in relationships if r[0] in table_names and r[2] in table_names]
        cross = [r for r in relationships if (r[0] in table_names) ^ (r[2] in table_names)]

        mermaid = generate_mermaid(schema_tables, internal)
        filename = f'{safe_filename(schema)}.md'
        path = output_dir / filename
        text = generate_markdown(mermaid, source, f'ER Diagram — schema `{schema}`')

        if cross:
            text += '\n## Cross-schema relationships\n\n'
            text += '| From | Column | To | Column |\n|---|---|---|---|\n'
            for from_table, from_col, to_table, to_col in cross:
                if from_table in table_names:
                    fm = table_meta.get(from_table, {'qualified': from_table})['qualified']
                    tm = table_meta.get(to_table, {'qualified': to_table})['qualified']
                else:
                    fm = table_meta.get(from_table, {'qualified': from_table})['qualified']
                    tm = table_meta.get(to_table, {'qualified': to_table})['qualified']
                text += f'| `{fm}` | `{from_col}` | `{tm}` | `{to_col}` |\n'

        path.write_text(text, encoding='utf-8')
        generated.append((schema, filename, len(schema_tables), len(internal), len(cross)))

    index = [
        '# Database ER Diagrams by Schema', '',
        f'Gerado a partir de `{source.name}`.', '',
        '| Schema | Tables | Internal relationships | Cross-schema |',
        '|---|---:|---:|---:|',
    ]
    for schema, filename, table_count, internal_count, cross_count in generated:
        index.append(f'| [`{schema}`]({filename}) | {table_count} | {internal_count} | {cross_count} |')
    index.append('')
    (output_dir / 'index.md').write_text('\n'.join(index), encoding='utf-8')
    return generated


def build_parser():
    parser = argparse.ArgumentParser(description='Converte CREATE TABLE SQL em Mermaid ER Diagram dentro de Markdown.')
    parser.add_argument('schema_sql', type=Path, help='Arquivo .sql de entrada')
    parser.add_argument('output', nargs='?', type=Path, help='Arquivo .md de saída no modo normal')
    parser.add_argument('--split-by-schema', action='store_true', help='Gera um Markdown por schema + index.md')
    parser.add_argument('--output-dir', type=Path, help='Diretório de saída para --split-by-schema')
    return parser


def main():
    args = build_parser().parse_args()
    source = args.schema_sql

    if not source.exists():
        raise SystemExit(f'Arquivo não encontrado: {source}')

    sql = source.read_text(encoding='utf-8-sig')
    tables, relationships, table_meta = parse_schema(sql)
    if not tables:
        raise SystemExit('Nenhum CREATE TABLE encontrado.')

    if args.split_by_schema:
        output_dir = args.output_dir or source.with_name(f'{source.stem}_schemas')
        generated = split_by_schema(tables, relationships, table_meta, source, output_dir)
        print(f'OK: {output_dir / "index.md"}')
        print(f'Schemas: {len(generated)}')
        print(f'Tabelas: {len(tables)}')
        print(f'Relacionamentos: {len(relationships)}')
        return

    output = args.output or source.with_suffix('.md')
    mermaid = generate_mermaid(tables, relationships)
    output.write_text(generate_markdown(mermaid, source), encoding='utf-8')
    print(f'OK: {output}')
    print(f'Tabelas: {len(tables)}')
    print(f'Relacionamentos: {len(relationships)}')


if __name__ == '__main__':
    main()