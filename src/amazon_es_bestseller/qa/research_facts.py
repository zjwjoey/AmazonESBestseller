"""Extract comparable packaging counts and usage restrictions from reviewed fields."""
from __future__ import annotations

import re


INTEGER = r"(\d{1,3}(?:[. ]\d{3})+|\d+)"
PIECES = r"(?:piezas?|unidad(?:es)?|hojas?|articulos?)"
PACK = r"(?:pack|paquete|lote)(?:s)?\s+de"
PIECE_COUNT = re.compile(r"(?<![\d.,])" + INTEGER + r"\s+" + PIECES + r"\b")
PACK_COUNT = re.compile(r"\b" + PACK + r"\s+" + INTEGER + r"\b")
VARIANT_PACK = re.compile(
    r"(?<![\d.,])" + INTEGER + r"\s+" + PIECES + r"\s*\(\s*" + PACK + r"\s+" + INTEGER + r"\s*\)"
)
VARIANT_NAMED_PACK = re.compile(PIECES + r"\s*\(\s*(?:paquete|pack|lote)\b")
MULTIPACK = re.compile(r"(?<![\d.,])" + INTEGER + r"\s*[x×]\s*" + INTEGER + r"\s+" + PIECES + r"\b")
TITLE_NESTED_PACK = re.compile(
    r"(?<![\d.,])" + INTEGER + r"\s+(?:" + PIECES + r"|rollos?)\s*\(\s*"
    + INTEGER + r"\s+paquetes?\s+de\s+" + INTEGER + r"\b"
)
ITEM = r"(?:clips?|pinzas?|diademas?|aros? de pelo|cuchillas?|pastillas?|esponjas?|toallitas?)"
BODY_COUNTS = (
    re.compile(r"\b(?:el paquete incluye|contenido (?:de la caja|del paquete))\s*:?\s*" + INTEGER
               + r"\s*(?:[x×*]\s*)?(" + ITEM + r")\b"),
    re.compile(r"\b(?:estos?|estas?)\s+" + INTEGER + r"\s+(?:[a-z]+\s+){0,2}(" + ITEM + r")\b"),
    re.compile(r"(?m)^(?:[a-z-]+\s+){0,3}" + INTEGER + r"\s+" + PIECES
               + r"\s+(?:de\s+)?(" + ITEM + r")\b"),
)


def _integer(value):
    return int(value.replace(".", "").replace(" ", ""))


def _single_count(pattern, value):
    counts = {_integer(match) for match in pattern.findall(value)}
    return next(iter(counts)) if len(counts) == 1 else None


def package_conflicts(values):
    title, variant = values["title_es_raw"], values["selected_variation_raw"]
    title_pieces = _single_count(PIECE_COUNT, title)
    title_pack, variant_pack = (_single_count(PACK_COUNT, value) for value in (title, variant))
    variant_pieces = _single_count(PIECE_COUNT, variant)
    title_multipliers = {_integer(count) * _integer(size) for count, size in MULTIPACK.findall(title)}
    if len(title_multipliers) == 1:
        title_pieces = next(iter(title_multipliers))
    explicit_variant = VARIANT_PACK.search(variant)
    if explicit_variant:
        variant_total = _integer(explicit_variant[1]) * _integer(explicit_variant[2])
    else:
        # "1 unidad (Paquete azul y rosa)" describes a sale unit with unspecified contents.
        variant_total = None if VARIANT_NAMED_PACK.search(variant) else variant_pieces
    if nested_title := TITLE_NESTED_PACK.search(title):
        total, packages, per_package = map(_integer, nested_title.groups())
        if total == packages * per_package:
            title_pieces, title_pack = total, packages
            # Some selected labels repeat the total alongside the division into packages.
            if explicit_variant and (_integer(explicit_variant[1]), variant_pack) == (total, packages):
                variant_total = total
    label_fields = ["title_es_raw", "selected_variation_raw"]
    evidence = [title[:250], variant[:180]]
    result = []
    if title_pieces and variant_total and title_pieces != variant_total:
        result.append({"code": "EXPLICIT_PIECES_CONFLICT", "fields": label_fields, "evidence": evidence})
    if title_pack and variant_pack and title_pack != variant_pack:
        # Catalog titles can use Pack de N for a total number of items.
        same_contents = variant_total in {title_pieces, title_pack}
        both_state_package_counts = bool(
            title_pieces and variant_pieces and title_pieces == variant_pieces and not explicit_variant)
        if (not same_contents or both_state_package_counts) and (
                1 not in (title_pack, variant_pack) or both_state_package_counts):
            result.append({"code": "EXPLICIT_PACKAGES_CONFLICT", "fields": label_fields, "evidence": evidence})

    agreed_total = title_pieces or title_pack
    if agreed_total and variant_total == agreed_total:
        conflicts = {}
        for field in ("product_description", "feature_bullets"):
            for pattern in BODY_COUNTS:
                for match in pattern.finditer(values[field]):
                    noun = match[2].split()[0].rstrip("s")
                    related = re.search(r"\b" + re.escape(noun) + r"s?\b", title)
                    hair_clips = noun == "clip" and re.search(r"\bpinzas?\b", title)
                    if (related or hair_clips) and _integer(match[1]) != agreed_total:
                        conflicts.setdefault(field, []).append(match[0])
        if conflicts:
            result.append({"code": "PACK_CONTENT_CONFLICT", "fields": [*label_fields, *conflicts],
                           "evidence": [*evidence, *(part for parts in conflicts.values() for part in parts)]})
    return result


RESTRICTION_START = re.compile(
    r"\b(?:no (?:es |son )?(?:para|apt[oa]s?|compatible(?:s)?|usar|utilizar|lavar|"
    r"introducir|sumergir|ingerir|mirar|superar)|sin (?:la )?tapa|"
    r"(?:solo|unicamente) (?:para uso|para esmalte|para adultos|para exteriores|"
    r"para interiores|apt[oa]s?|compatible(?:s)?)|"
    r"mantener (?:fuera del alcance|alejado)|mantenga (?:fuera del alcance|alejado)|"
    r"evitar el contacto|retir[ae] (?:la )?tapa)\b"
)
POLISH = re.compile(r"\besmalte (?:de unas )?(?:normal|regular)\b")
NEGATION_ZH = re.compile(r"不(?:适用|适合|可|能|要|得|兼容|用于|支持|建议|带)|"
                         r"勿|禁止|仅(?:供|限|适用|可|作)|远离|避免|拿掉|取下|移除|"
                         r"(?:接触|够|触及)不到|(?:范围|可及范围)之外")
POLISH_ZH = re.compile(
    r"(?:不(?:适用(?:于)?|适合|可(?:用于)?|支持|兼容)|请勿用于|禁止用于)"
    r"[^。；;\n]{0,16}(?:普通|常规|传统|一般)(?:的)?(?:指甲油|甲油)"
    r"|(?:普通|常规|传统|一般)(?:的)?(?:指甲油|甲油)[^。；;\n]{0,14}"
    r"(?:不适用|不可(?:用|固化)|不能(?:用|固化)|无法固化)"
)
_DISPLAY_SAFETY = (
    (re.compile(r"\b(?:solo para uso externo|uso externo solamente|for external use only)\b"),
     (re.compile(r"(?<![非不])(?:仅|只|限)\s*(?:供|限|可|用于|作)?\s*外(?:用|部使用)"),)),
    (re.compile(r"\bno perforar ni tirar al fuego\b"),
     (re.compile(r"(?:勿|禁止|不要|不得|不可)[^。；，,\n]{0,12}(?:穿孔|刺穿|打孔)"),
      re.compile(r"(?:勿|禁止|不要|不得|不可)[^。；，,\n]{0,20}(?:投入火中|投进火中|扔进火里|焚烧|投入火里)"))),
    (re.compile(r"\b(?:bajo (?:la )?)?vigilancia directa de (?:un )?adulto\b"),
     (re.compile(r"(?<![无不免])(?:须|必须|应|需|要|请|只能|仅可)\s*(?:在|由)\s*"
                 r"(?:成人|成年人|大人)\s*直接\s*(?:监督|看护|监护|照看)"),)),
)


def restriction_clauses(value):
    """Return each normalized source clause that needs its own translation anchor."""
    result = {}
    for sentence in re.split(r"(?<!\d)\.|\.(?!\d)|[!?;。；\n]|\s*[()]", value):
        markers = list(RESTRICTION_START.finditer(sentence))
        for i, marker in enumerate(markers):
            end = markers[i + 1].start() if i + 1 < len(markers) else len(sentence)
            clause = " ".join(sentence[marker.start():end].strip(" ,:").split())
            if clause:
                result[clause] = "ordinary_nail_polish" if POLISH.search(clause) and clause.startswith("no ") else ""
    return result


def accepts_restriction(kind, target_anchor):
    if kind == "ordinary_nail_polish":
        return bool(POLISH_ZH.search(target_anchor))
    return bool(NEGATION_ZH.search(target_anchor))


def missing_known_restrictions(source, target):
    """Check known restricted objects in a displayed bilingual field."""
    missing = [clause for clause, kind in restriction_clauses(source).items()
               if kind and not accepts_restriction(kind, target)]
    for original, required in _DISPLAY_SAFETY:
        if (hit := original.search(source)) and not all(term.search(target) for term in required):
            missing.append(hit[0])
    return missing
