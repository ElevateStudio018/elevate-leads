"""Branschindelning: SNI-koder (SNI 2007 och SNI 2025) och nyckelord i namn/beskrivning."""
from __future__ import annotations

import re
from dataclasses import dataclass, field


@dataclass(frozen=True)
class Industry:
    label: str
    core: bool                     # en av de prioriterade branscherna i uppdraget
    keywords: tuple[str, ...]      # regex-mönster (gemener, med åäö)
    sni: tuple[str, ...] = field(default_factory=tuple)  # SNI-prefix som entydigt pekar hit


# Ordningen spelar roll: specifika yrken före breda kategorier.
INDUSTRIES: tuple[Industry, ...] = (
    Industry("Badrumsrenovering", True, (r"badrum", r"våtrum")),
    Industry("Takläggare", True, (r"\btak(?:l|s|e|\b|ar|ent|arbet|bygg|plåt|renov|mont)", r"takläggning", r"takservice")),
    Industry("Plåtslagare", True, (r"plåt",)),
    Industry("Elektriker", True, (r"\bel\b", r"\belektri", r"\belinstall", r"\belservice", r"\belteknik",
                                   r"\belkraft", r"\belfirma", r"\bel-", r"\belarbet", r"\belmontage",
                                   r"\belbolag", r"\belentrepren"), ("4321",)),
    Industry("VVS och rörmokare", True, (r"\bvvs", r"\brör(?:mok|lägg|service|firma|teknik|install|\b)",
                                          r"\bvärme(?:teknik|service|install)?\b", r"\bsanitet"), ("4322",)),
    Industry("Målare", True, (r"\bmåler", r"\bmålar", r"\bmålning", r"\btapet"), ("4334",)),
    Industry("Kakelsättare", True, (r"\bkakel", r"plattsätt", r"klinker")),
    Industry("Golvläggare", True, (r"\bgolv", r"parkett")),
    Industry("Fasadarbeten", True, (r"\bfasad", r"\bputs", r"\bmur(?:are|ning|eri|verk)"), ("4331",)),
    Industry("Dränering", True, (r"\bdräner",)),
    Industry("Rivning och sanering", True, (r"\briv(?:ning|nings|er)", r"\bsaner", r"asbest", r"håltagning",
                                             r"\bdemoler"), ("4311",)),
    Industry("Arborister och trädfällning", True, (r"arborist", r"trädfäll", r"trädvård", r"\bstubb",
                                                   r"\bträd(?:service|beskär|tjänst)")),
    Industry("Landskapsentreprenörer", True, (r"landskap", r"utemiljö", r"stenläggning", r"markplatt")),
    Industry("Trädgårdsföretag", True, (r"trädgård", r"\bgräs", r"gröna ytor"), ("813",)),
    Industry("Markarbeten och anläggning", True, (r"\bmark(?:arbet|entrepren|bygg|service|teknik|anlägg|montage|plan|\b)",
                                                   r"\banläggning", r"\bschakt", r"\bgräv", r"\bgrundläggning",
                                                   r"\bentreprenadmaskin"), ("4312", "4313")),
    Industry("Städning", True, (r"\bstäd", r"lokalvård", r"fönsterputs", r"rengöring", r"\bpuhastus"),
             ("8121", "8122", "8129")),
    Industry("Flyttfirmor", True, (r"\bflytt",), ("4942",)),
    Industry("Snickare", True, (r"snick", r"\btimmer", r"\baltan", r"\bkökmont", r"köksmont", r"\btrapp"), ("4332",)),
    Industry("Golv och vägg", True, (), ("4333",)),
    Industry("Renoveringsföretag", True, (r"\brenover", r"\bombygg", r"\breno\b")),
    Industry("Byggföretag", True, (r"\bbygg", r"byggnation", r"\bentrepren", r"\bhantverk", r"\bhusbygg"),
             ("41", "4399", "4339", "4391", "4329", "4335", "4341", "4342", "4399")),
    # Liknande lokala serviceföretag
    Industry("Ventilation", False, (r"ventilation", r"\bventil",), ("4324",)),
    Industry("Isolering", False, (r"\bisoler",), ("4323",)),
    Industry("Glasmästeri", False, (r"glasmäst", r"\bglas\b")),
    Industry("Solceller och värmepumpar", False, (r"solcell", r"värmepump", r"solenergi", r"laddbox")),
    Industry("Låssmed", False, (r"låssmed", r"\blås\b", r"låsservice")),
    Industry("Fönster och dörrar", False, (r"fönster", r"\bdörr")),
    Industry("Sotning", False, (r"sotning", r"skorsten")),
    Industry("Brunnsborrning", False, (r"brunnsborr", r"\bbrunn",)),
    Industry("Anläggning (övrigt)", False, (), ("42",)),
)

INDUSTRY_LABELS = [i.label for i in INDUSTRIES]
CORE_LABELS = {i.label for i in INDUSTRIES if i.core}

# SNI-prefix (siffror utan punkt) som avgränsar målgruppen vid import från SCB.
# Gäller både SNI 2007 och SNI 2025 eftersom avdelning 41–43, 81.2, 81.3 och 49.42 finns i båda.
TARGET_SNI_PREFIXES: tuple[str, ...] = ("41", "42", "43", "8121", "8122", "8129", "813", "4942", "0240")

# Avdelning 42 omfattar även stora infrastrukturbolag – tas bara med om namnet ger träff.
WEAK_SNI_PREFIXES: tuple[str, ...] = ("42", "0240")

_COMPILED = [(ind, [re.compile(p) for p in ind.keywords]) for ind in INDUSTRIES]

# Ord i namn som tyder på att företaget inte är en lokal tjänsteleverantör
NON_SERVICE_HINTS = re.compile(r"\b(fastighet(?:er)?|förvaltning|holding|invest|kapital|grossist|"
                               r"bostadsrättsförening|brf|stiftelse|kommun|region|förening)\b")

# Kända kedjor och stora bolag som inte är relevanta kunder (redigerbar lista).
CHAIN_PATTERNS = [re.compile(p) for p in (
    r"\bbravida\b", r"\bassemblin\b", r"\bcaverion\b", r"\bskanska\b", r"\bncc\b", r"\bpeab\b",
    r"\bjm\b", r"\bveidekke\b", r"\bbyggmax\b", r"\bcoor\b", r"\biss\b", r"\bsodexo\b", r"\binstalco\b",
    r"\bsecuritas\b", r"\bvattenfall\b", r"\bellevio\b", r"\bhemfrid\b", r"\bsweco\b", r"\bafry\b",
    r"\bsvevia\b", r"\bsvensk markservice\b", r"\bmarkservice\b", r"\bsamhall\b", r"\bloomis\b",
    r"\bmidroc\b", r"\bserneke\b", r"\bbesqab\b", r"\bnordic electrical\b", r"\bonninen\b",
    r"\bahlsell\b", r"\bdahl\b", r"\bbeijer\b", r"\bk-rauta\b", r"\bbauhaus\b", r"\bxl[- ]bygg\b",
    r"\bbygma\b", r"\bseniorservice\b", r"\bstädarna\b", r"\bhemstädarna\b", r"\bvardagsfrid\b",
    r"\belajo\b", r"\binfranord\b", r"\bpeab anläggning\b", r"\bsvenska kraftnät\b",
)]


def sni_digits(code: str | None) -> str:
    return re.sub(r"\D", "", code or "")


def sni_in_target(codes: list[str]) -> bool:
    return any(sni_digits(c).startswith(TARGET_SNI_PREFIXES) for c in codes if c)


def classify(name: str | None, sni_codes: list[str] | None = None, description: str | None = None,
             osm_hint: str | None = None) -> tuple[str | None, str | None, bool, int]:
    """Returnerar (bransch, källa, kärnbransch, säkerhet 0–100). None om inget relevant hittas."""
    name_l = (name or "").lower()
    codes = [sni_digits(c) for c in (sni_codes or []) if sni_digits(c)]

    # 1) Nyckelord i namnet är mest träffsäkert för det specifika yrket.
    for ind, patterns in _COMPILED:
        if any(p.search(name_l) for p in patterns):
            confidence = 90 if any(c.startswith(TARGET_SNI_PREFIXES) for c in codes) else 70
            return ind.label, "namn", ind.core, confidence

    # 2) OSM-taggen (craft=electrician osv.)
    if osm_hint:
        ind = next((i for i in INDUSTRIES if i.label == osm_hint), None)
        if ind:
            return ind.label, "OpenStreetMap", ind.core, 80

    # 3) SNI-kod
    for code in codes:
        for ind in INDUSTRIES:
            if any(code.startswith(p) for p in ind.sni):
                if code.startswith(WEAK_SNI_PREFIXES) and ind.label == "Anläggning (övrigt)":
                    continue
                return ind.label, "SNI", ind.core, 75
    if any(c.startswith(("43", "41")) for c in codes):
        return "Byggföretag", "SNI", True, 60

    # 4) Verksamhetsbeskrivning (bara början – den är ofta lång och allmän)
    desc = (description or "").lower()[:300]
    if desc:
        for ind, patterns in _COMPILED:
            if any(p.search(desc) for p in patterns):
                return ind.label, "verksamhetsbeskrivning", ind.core, 55
    return None, None, False, 0


def is_chain(name: str | None) -> bool:
    name_l = (name or "").lower()
    return any(p.search(name_l) for p in CHAIN_PATTERNS)


def looks_non_service(name: str | None) -> bool:
    return bool(NON_SERVICE_HINTS.search((name or "").lower()))


# OSM craft/office-taggar → bransch
OSM_CRAFT_MAP = {
    "electrician": "Elektriker", "plumber": "VVS och rörmokare", "hvac": "VVS och rörmokare",
    "heating_engineer": "VVS och rörmokare", "roofer": "Takläggare", "carpenter": "Snickare",
    "joiner": "Snickare", "painter": "Målare", "tiler": "Kakelsättare", "floorer": "Golvläggare",
    "parquet_layer": "Golvläggare", "builder": "Byggföretag", "gardener": "Trädgårdsföretag",
    "landscaper": "Landskapsentreprenörer", "insulation": "Isolering", "glaziery": "Glasmästeri",
    "metal_construction": "Plåtslagare", "sheet_metal": "Plåtslagare", "stonemason": "Fasadarbeten",
    "plasterer": "Fasadarbeten", "cleaning": "Städning", "window_construction": "Fönster och dörrar",
    "scaffolder": "Byggföretag", "chimney_sweeper": "Sotning", "arborist": "Arborister och trädfällning",
    "tree_surgeon": "Arborister och trädfällning", "construction_company": "Byggföretag",
    "contractor": "Byggföretag", "locksmith": "Låssmed", "removals": "Flyttfirmor",
    "moving_company": "Flyttfirmor", "removal_company": "Flyttfirmor", "drainage": "Dränering",
    "demolition": "Rivning och sanering", "excavation": "Markarbeten och anläggning",
}
