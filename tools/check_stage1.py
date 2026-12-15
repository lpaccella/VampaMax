"""Validate local Stage 1 evidence, tariffs, quotas, budget, and closure."""

import argparse
from calendar import monthrange
from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal, InvalidOperation
import json
from pathlib import Path
import re
import sys
from urllib.parse import urlsplit


SOURCE_IDS = (
    "google", "github", "gitlab", "postman", "shodan", "grayhatwarfare", "urlscan", "wayback",
)
PROJECT_DIR = Path(__file__).resolve().parents[1]
SOURCE_DIR = PROJECT_DIR / "docs" / "etapa-1" / "fuentes"
TARIFFS_PATH = SOURCE_DIR.parent / "tarifas.json"
SCENARIOS_PATH = SOURCE_DIR.parent / "escenarios.json"
BUDGET_PATH = SOURCE_DIR.parent / "presupuesto.md"
TARIFF_CATEGORIES = ("fuentes", "ia", "ocr", "infraestructura", "copias", "transferencia")
TARIFF_TYPES = ("cuota incluida", "costo fijo", "precio por unidad", "precio desconocido")
STATUSES = ("probado", "restringido", "no disponible", "pendiente")
EVIDENCE_TYPES = ("documental", "simulada", "en vivo")
OBSERVATION_RESULTS = ("encontrado", "vacío", "parcial", "restringido", "fallo")
INTERVAL_HOURS = {
    "1 hora": 1, "6 horas": 6, "12 horas": 12, "24 horas": 24,
    "48 horas": 48, "1 semana": 168, "15 días": 360,
}
PHASES = ("inventario", "seguimiento")
TIME_QUOTAS = {
    "segundo": ("segundo",), "minuto": ("minuto",), "10 minutos": ("10 minutos",),
    "hora": ("hora",), "día": ("día",), "mes": ("mes",),
    "minuto, hora y día, con límites independientes": ("minuto", "hora", "día"),
}
RESULT_QUOTAS = {
    "por página": "resultados_por_pagina", "por consulta": "resultados_por_consulta",
    "por búsqueda": "resultados_por_consulta",
    "por búsqueda o listado de archivos de un bucket": "resultados_por_consulta",
}
BUDGET_FIXED = (
    ("Fuentes · GitHub Free", "github-free"),
    ("Fuentes · GitLab.com Free", "gitlab-free"),
    ("Fuentes · Postman Free", "postman-free"),
    ("Fuentes · GrayHatWarfare Registered", "grayhatwarfare-registered"),
    ("Fuentes · urlscan.io Free", "urlscan-free"),
    ("Fuentes · acceso público Wayback", "wayback-cdx-publico"),
    ("Infraestructura · un Droplet Basic", "infra-digitalocean-basic"),
    ("Copias · una suscripción a Spaces Standard", "copias-digitalocean-spaces-base"),
)
BUDGET_PENDING_TARIFFS = (
    "google-toda-la-web", "github-alto-volumen", "gitlab-ultimate", "postman-enterprise", "shodan-enterprise",
)
BUDGET_OPTIONAL_TARIFFS = (
    "gitlab-premium", "postman-solo", "shodan-membership", "shodan-freelancer",
    "grayhatwarfare-premium", "urlscan-automate", "infra-tailscale-standard",
)
TOKENS_PER_RATE = 1_000_000
OCR_PAGES_PER_DOCUMENT = 3
BACKUP_GIB_PER_COMPANY = 5
BACKUP_INCLUDED_GIB = 250
TRANSFER_GIB_PER_COMPANY = {
    "inventario": (Decimal("1"), Decimal("0.25")),
    "seguimiento": (Decimal("2"), Decimal("0.5")),
}
GOOGLE_LEGACY_END = date(2027, 1, 1)
MATRIX_COLUMNS = ("Fuente", "Acceso", "Cobertura", "Cuota", "Costo", "Ficha")
CLOSE_COLUMNS = (
    "Fuente", "Tipo", "Decisión", "Estado", "Referencia de aprobación",
    "Prueba de acceso", "Prueba de cobertura", "Aceptación del costo",
)


def require_object(value, path, fields):
    if not isinstance(value, dict):
        raise ValueError(f"{path}: se esperaba un objeto JSON")
    for field in fields.split():
        if field not in value:
            raise ValueError(f"{path}.{field}: campo obligatorio ausente")


def require_text(value, path):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{path}: se esperaba texto no vacío")


def require_date(value, path):
    require_text(value, path)
    try:
        if date.fromisoformat(value).isoformat() == value:
            return
    except ValueError:
        pass
    raise ValueError(f"{path}: se esperaba una fecha válida en formato AAAA-MM-DD")


def require_choice(value, path, choices):
    if value not in choices:
        raise ValueError(f"{path}: usa uno de estos valores: {', '.join(choices)}")


def is_unknown(value, path):
    if not isinstance(value, dict):
        return False
    if value.keys() != {"desconocido"}:
        raise ValueError(f"{path}: usa un valor conocido o un objeto con el motivo en 'desconocido'")
    require_text(value["desconocido"], f"{path}.desconocido")
    return True


def require_known_or_unknown(value, path, require_known=require_text):
    if not is_unknown(value, path):
        require_known(value, path)


def require_array(value, path, *, nonempty=False):
    if not isinstance(value, list) or (nonempty and not value):
        expected = "un arreglo no vacío" if nonempty else "un arreglo"
        raise ValueError(f"{path}: se esperaba {expected}")


def require_reference(value, path, references):
    require_text(value, path)
    if value not in references:
        raise ValueError(f"{path}: el ID indicado no existe en referencias")


def read_references(items):
    require_array(items, "referencias")
    references = {}
    for index, item in enumerate(items):
        path = f"referencias[{index}]"
        require_object(item, path, "id tipo fecha referencia resumen")
        require_text(item["id"], f"{path}.id")
        if item["id"] in references:
            raise ValueError(f"{path}.id: ID de referencia duplicado")
        require_choice(item["tipo"], f"{path}.tipo", EVIDENCE_TYPES)
        require_date(item["fecha"], f"{path}.fecha")
        require_text(item["referencia"], f"{path}.referencia")
        require_text(item["resumen"], f"{path}.resumen")
        references[item["id"]] = item["tipo"]
    return references


def validate_access(access, references):
    require_object(access, "acceso", "estado detalle evidencia")
    require_choice(access["estado"], "acceso.estado", STATUSES)
    require_text(access["detalle"], "acceso.detalle")
    require_array(access["evidencia"], "acceso.evidencia")
    for index, reference in enumerate(access["evidencia"]):
        require_reference(reference, f"acceso.evidencia[{index}]", references)
    if access["estado"] == "probado" and not any(
        references[reference] == "en vivo" for reference in access["evidencia"]
    ):
        raise ValueError("acceso.evidencia: el acceso probado exige una referencia en vivo")


def read_expected_samples(expected):
    path = "resultado_esperado"
    samples = set()
    if is_unknown(expected, path):
        return samples
    require_array(expected, path, nonempty=True)
    for index, item in enumerate(expected):
        item_path = f"{path}[{index}]"
        require_object(item, item_path, "muestra descripcion")
        require_text(item["muestra"], f"{item_path}.muestra")
        if item["muestra"] in samples:
            raise ValueError(f"{item_path}.muestra: ID de muestra duplicado")
        require_text(item["descripcion"], f"{item_path}.descripcion")
        samples.add(item["muestra"])
    return samples


def validate_coverage(coverage, expected_samples, references):
    require_object(coverage, "cobertura", "estado detalle documentada observada")
    require_choice(coverage["estado"], "cobertura.estado", STATUSES)
    require_text(coverage["detalle"], "cobertura.detalle")
    require_known_or_unknown(coverage["documentada"], "cobertura.documentada")
    require_array(coverage["observada"], "cobertura.observada")
    confirmed_samples = set()
    for index, item in enumerate(coverage["observada"]):
        path = f"cobertura.observada[{index}]"
        require_object(item, path, "muestra consulta resultado detalle evidencia")
        require_text(item["muestra"], f"{path}.muestra")
        if item["muestra"] not in expected_samples:
            raise ValueError(f"{path}.muestra: debe corresponder a resultado_esperado")
        require_text(item["consulta"], f"{path}.consulta")
        require_choice(item["resultado"], f"{path}.resultado", OBSERVATION_RESULTS)
        require_text(item["detalle"], f"{path}.detalle")
        require_reference(item["evidencia"], f"{path}.evidencia", references)
        if item["resultado"] == "encontrado":
            require_object(item, path, "referencia_resultado")
            require_text(item["referencia_resultado"], f"{path}.referencia_resultado")
            if references[item["evidencia"]] == "en vivo":
                confirmed_samples.add(item["muestra"])

    if coverage["estado"] == "probado":
        if not expected_samples:
            raise ValueError("resultado_esperado: define la muestra para marcar la cobertura como probado")
        missing_samples = expected_samples - confirmed_samples
        if missing_samples:
            sample_ids = ", ".join(sorted(missing_samples))
            raise ValueError(
                f"cobertura.observada: falta un resultado encontrado en vivo para: {sample_ids}"
            )


def require_count(value, path):
    if type(value) is not int or value < 0:
        raise ValueError(f"{path}: se esperaba un entero mayor o igual a cero")


def require_amount(value, path):
    if type(value) is int and value >= 0:
        return
    if isinstance(value, Decimal) and value.is_finite() and value >= 0:
        return
    raise ValueError(f"{path}: se esperaba un importe numérico mayor o igual a cero")


def require_currency(value, path):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Z]{3}", value):
        raise ValueError(f"{path}: se esperaba un código de moneda de tres letras mayúsculas")


def validate_quotas(items, references):
    if is_unknown(items, "cuotas"):
        return
    require_array(items, "cuotas", nonempty=True)
    for index, item in enumerate(items):
        path = f"cuotas[{index}]"
        require_object(item, path, "limite unidad periodo ambito referencia")
        require_known_or_unknown(item["limite"], f"{path}.limite", require_count)
        for field in ("unidad", "periodo", "ambito"):
            require_known_or_unknown(item[field], f"{path}.{field}")
        require_reference(item["referencia"], f"{path}.referencia", references)


def validate_tariffs(items, references):
    if is_unknown(items, "tarifa"):
        return
    require_array(items, "tarifa", nonempty=True)
    for index, item in enumerate(items):
        path = f"tarifa[{index}]"
        require_object(item, path, "importe moneda impuestos unidad fecha referencia")
        require_known_or_unknown(item["importe"], f"{path}.importe", require_amount)
        require_known_or_unknown(item["moneda"], f"{path}.moneda", require_currency)
        require_known_or_unknown(item["impuestos"], f"{path}.impuestos")
        require_known_or_unknown(item["unidad"], f"{path}.unidad")
        require_known_or_unknown(item["fecha"], f"{path}.fecha", require_date)
        require_reference(item["referencia"], f"{path}.referencia", references)


def validate_source(record, source):
    require_object(
        record, "ficha",
        "fuente fecha estado motivo plan acceso resultado_esperado cobertura paginacion cuotas "
        "condiciones tarifa referencias",
    )
    if record["fuente"] != source:
        raise ValueError(f"fuente: debe coincidir con el ID solicitado ({source})")
    require_date(record["fecha"], "fecha")
    require_choice(record["estado"], "estado", STATUSES)
    require_text(record["motivo"], "motivo")
    for field in ("plan", "paginacion", "condiciones"):
        require_known_or_unknown(record[field], field)

    references = read_references(record["referencias"])
    validate_access(record["acceso"], references)
    expected_samples = read_expected_samples(record["resultado_esperado"])
    validate_coverage(record["cobertura"], expected_samples, references)
    if record["cobertura"]["estado"] == "probado" and record["acceso"]["estado"] != "probado":
        raise ValueError("acceso.estado: la cobertura probada exige acceso probado")
    if record["estado"] == "probado" and record["cobertura"]["estado"] != "probado":
        raise ValueError("cobertura.estado: la ficha con estado probado exige cobertura probada")
    validate_quotas(record["cuotas"], references)
    validate_tariffs(record["tarifa"], references)


def validate_tariff_item(item, path, references):
    require_object(
        item, path,
        "id categoria proveedor plan fecha tipo estado importe moneda impuestos unidad condiciones referencia",
    )
    for field in ("id", "proveedor", "condiciones"):
        require_text(item[field], f"{path}.{field}")
    require_date(item["fecha"], f"{path}.fecha")
    require_choice(item["categoria"], f"{path}.categoria", TARIFF_CATEGORIES)
    require_choice(item["tipo"], f"{path}.tipo", TARIFF_TYPES)
    require_choice(item["estado"], f"{path}.estado", ("documentado", "pendiente"))
    for field in ("plan", "unidad", "impuestos"):
        require_known_or_unknown(item[field], f"{path}.{field}")
    require_known_or_unknown(item["moneda"], f"{path}.moneda", require_currency)
    require_reference(item["referencia"], f"{path}.referencia", references)
    if "referencias_adicionales" in item:
        additional = item["referencias_adicionales"]
        require_array(additional, f"{path}.referencias_adicionales")
        for index, reference in enumerate(additional):
            require_reference(reference, f"{path}.referencias_adicionales[{index}]", references)

    unknown = is_unknown(item["importe"], f"{path}.importe")
    if unknown != (item["tipo"] == "precio desconocido"):
        raise ValueError(f"{path}.importe: debe corresponder al tipo de tarifa")
    if unknown:
        require_choice(item["estado"], f"{path}.estado", ("pendiente",))
    else:
        require_amount(item["importe"], f"{path}.importe")
    if item["estado"] == "pendiente" or "motivo" in item:
        require_object(item, path, "motivo")
        require_text(item["motivo"], f"{path}.motivo")

    if item["tipo"] == "cuota incluida":
        if item["importe"] != 0:
            raise ValueError(f"{path}.importe: una cuota incluida tiene importe adicional cero")
        require_object(item, path, "cuota")
        quota = item["cuota"]
        require_object(quota, f"{path}.cuota", "limite unidad periodo")
        require_count(quota["limite"], f"{path}.cuota.limite")
        for field in ("unidad", "periodo"):
            require_text(quota[field], f"{path}.cuota.{field}")


def validate_tariff_catalog(record):
    require_object(record, "catálogo", "fecha partidas referencias")
    require_date(record["fecha"], "fecha")
    references = read_references(record["referencias"])
    for index, item in enumerate(record["referencias"]):
        path = f"referencias[{index}]"
        require_choice(item["tipo"], f"{path}.tipo", ("documental",))
        try:
            url = urlsplit(item["referencia"])
            valid_url = url.scheme == "https" and url.hostname and not url.username
        except ValueError:
            valid_url = False
        if not valid_url or any(char.isspace() for char in item["referencia"]):
            raise ValueError(f"{path}.referencia: se esperaba una URL HTTPS oficial")

    require_array(record["partidas"], "partidas", nonempty=True)
    ids, categories, sources = set(), set(), set()
    for index, item in enumerate(record["partidas"]):
        path = f"partidas[{index}]"
        validate_tariff_item(item, path, references)
        if item["id"] in ids:
            raise ValueError(f"{path}.id: ID de partida duplicado")
        ids.add(item["id"])
        categories.add(item["categoria"])
        if item["categoria"] == "fuentes":
            require_object(item, path, "fuente")
            require_choice(item["fuente"], f"{path}.fuente", SOURCE_IDS)
            sources.add(item["fuente"])

    for label, covered, required in (
        ("categorías", categories, TARIFF_CATEGORIES),
        ("fuentes", sources, SOURCE_IDS),
    ):
        missing = [name for name in required if name not in covered]
        if missing:
            raise ValueError(f"partidas: faltan {label}: {', '.join(missing)}")


def followup_dates(start, end, interval):
    if interval == "1 mes":
        months = (end.year - start.year) * 12 + end.month - start.month
        for offset in range(1, months + 1):
            year, month_index = divmod(start.year * 12 + start.month - 1 + offset, 12)
            month = month_index + 1
            due = start.replace(year=year, month=month, day=min(start.day, monthrange(year, month)[1]))
            if due <= end:
                yield due
    else:
        step = timedelta(hours=INTERVAL_HOURS[interval])
        for cycle in range(1, (end - start) // step + 1):
            yield start + cycle * step


def calls_per_cycle(profile):
    queries = profile["consultas"]
    pages = queries * profile["paginas_por_consulta"]
    retries = pages * profile["reintentos_por_pagina"]
    return {"consultas": queries, "paginas": pages, "reintentos": retries, "llamadas": pages + retries}


def quota_bucket(instant, period):
    if period == "mes":
        return instant.year, instant.month
    if period == "día":
        return instant.date()
    if period == "hora":
        return instant.replace(minute=0, second=0, microsecond=0)
    if period == "10 minutos":
        return instant.replace(minute=instant.minute // 10 * 10, second=0, microsecond=0)
    if period == "minuto":
        return instant.replace(second=0, microsecond=0)
    return instant.replace(microsecond=0)


def period_peak(calendar, amounts, period):
    if period in RESULT_QUOTAS:
        return max((amounts[phase] for phase in calendar if calendar[phase]), default=0)
    buckets = Counter()
    for phase, instants in calendar.items():
        for instant in instants:
            buckets[quota_bucket(instant, period)] += amounts[phase]
    return max(buckets.values(), default=0)


def quota_outcome(quota, peaks, reference_type):
    for field in ("limite", "periodo", "unidad"):
        value = quota[field]
        if isinstance(value, dict):
            return "desconocida", value["desconocido"]
    if reference_type == "simulada":
        return "desconocida", "La referencia de la cuota es simulada."
    excess = max(peaks.values()) - quota["limite"]
    if excess > 0:
        return "excedida", f"exceso de {excess}"
    return "suficiente", ""


def read_quota_profiles(profiles, source_records, tariffs):
    require_object(profiles, "fuentes", " ".join(SOURCE_IDS))
    if profiles.keys() != set(SOURCE_IDS):
        raise ValueError("fuentes: usa los ocho ID de fichas")
    tariff_items = {item["id"]: item for item in tariffs["partidas"]}
    prepared = {}
    for source, profile in profiles.items():
        path = f"fuentes.{source}"
        require_object(profile, path, "modalidad validar operaciones comparaciones")
        require_text(profile["modalidad"], f"{path}.modalidad")
        require_text(profile["validar"], f"{path}.validar")
        operations = profile["operaciones"]
        require_object(operations, f"{path}.operaciones", "")
        if not operations:
            raise ValueError(f"{path}.operaciones: define al menos una operación")
        for name, operation in operations.items():
            operation_path = f"{path}.operaciones.{name}"
            require_text(name, f"{path}.operaciones")
            require_object(operation, operation_path, "inventario seguimiento")
            for phase in PHASES:
                workload = operation[phase]
                workload_path = f"{operation_path}.{phase}"
                require_object(workload, workload_path, "consultas paginas_por_consulta reintentos_por_pagina")
                for key in ("consultas", "paginas_por_consulta", "reintentos_por_pagina"):
                    require_count(workload[key], f"{workload_path}.{key}")
                if workload["consultas"] and not workload["paginas_por_consulta"]:
                    raise ValueError(f"{workload_path}.paginas_por_consulta: se requiere la primera página")
            for key in ("creditos_por_llamada", "resultados_por_pagina"):
                if key in operation:
                    require_count(operation[key], f"{operation_path}.{key}")

        source_record = source_records[source]
        references = {item["id"]: item for item in source_record["referencias"]}
        checks = {}
        require_array(profile["comparaciones"], f"{path}.comparaciones", nonempty=True)
        for number, comparison in enumerate(profile["comparaciones"]):
            comparison_path = f"{path}.comparaciones[{number}]"
            require_object(comparison, comparison_path, "id operacion metrica ambito referencia")
            for field in ("id", "operacion", "ambito"):
                require_text(comparison[field], f"{comparison_path}.{field}")
            name = comparison["id"]
            if name in checks:
                raise ValueError(f"{comparison_path}.id: ID de comparación duplicado")
            operation = operations.get(comparison["operacion"])
            if operation is None:
                raise ValueError(f"{comparison_path}.operacion: no existe en operaciones")
            metric = comparison["metrica"]
            require_choice(
                metric, f"{comparison_path}.metrica",
                ("llamadas", "creditos", "resultados_por_pagina", "resultados_por_consulta"),
            )
            extra = {"creditos": "creditos_por_llamada", "resultados_por_consulta": "resultados_por_pagina"}
            if metric != "llamadas" and extra.get(metric, metric) not in operation:
                raise ValueError(f"{comparison_path}.metrica: falta el supuesto de conversión")
            require_reference(comparison["referencia"], f"{comparison_path}.referencia", references)
            quotas = source_record["cuotas"]
            if isinstance(quotas, dict):
                quota = dict.fromkeys(("limite", "periodo", "unidad", "ambito"), quotas)
            else:
                matches = [
                    quota for quota in quotas
                    if quota["referencia"] == comparison["referencia"] and quota["ambito"] == comparison["ambito"]
                ]
                if len(matches) != 1:
                    raise ValueError(f"{comparison_path}.ambito: se esperaba una cuota única en la ficha")
                quota = matches[0]
            period = quota["periodo"]
            if isinstance(period, dict):
                periods = ()
            elif period in RESULT_QUOTAS and metric == RESULT_QUOTAS[period]:
                periods = (period,)
            elif period in TIME_QUOTAS and metric in ("llamadas", "creditos"):
                periods = TIME_QUOTAS[period]
            else:
                raise ValueError(f"{comparison_path}.metrica: incompatible con el período {period}")
            if "tarifa" in comparison:
                require_reference(comparison["tarifa"], f"{comparison_path}.tarifa", tariff_items)
                tariff = tariff_items[comparison["tarifa"]]
                if (
                    tariff.get("fuente") != source or tariff["tipo"] != "cuota incluida"
                    or tariff["cuota"]["limite"] != quota["limite"] or tariff["cuota"]["periodo"] != period
                ):
                    raise ValueError(f"{comparison_path}.tarifa: la cuota incluida difiere de la ficha")
            checks[name] = (comparison, quota, periods, references[comparison["referencia"]])
        prepared[source] = (operations, checks)
    return prepared


def model_source_load(calendar, companies, operations, checks):
    cycles = {
        name: {phase: calls_per_cycle(operation[phase]) for phase in PHASES}
        for name, operation in operations.items()
    }
    calls = {phase: companies * sum(item[phase]["llamadas"] for item in cycles.values()) for phase in PHASES}
    peaks = {"dia": {}, "mes": {}, "cuotas": {}}
    for label, period in (("dia", "día"), ("mes", "mes")):
        peaks[label] = {
            phase: period_peak({phase: calendar[phase]}, calls, period)
            for phase in PHASES
        }
        peaks[label]["total"] = period_peak(calendar, calls, period)
    results = []
    for name, (comparison, quota, periods, reference) in checks.items():
        operation_name = comparison["operacion"]
        operation = operations[operation_name]
        metric = comparison["metrica"]
        amounts = {}
        for phase in PHASES:
            phase_calls = cycles[operation_name][phase]["llamadas"] * companies
            if metric == "llamadas":
                amount = phase_calls
            elif metric == "creditos":
                amount = phase_calls * operation["creditos_por_llamada"]
            else:
                workload = operation[phase]
                amount = 0
                if workload["consultas"]:
                    amount = operation["resultados_por_pagina"]
                    if metric == "resultados_por_consulta":
                        amount *= workload["paginas_por_consulta"]
            amounts[phase] = amount
        maxima = {period: period_peak(calendar, amounts, period) for period in periods}
        peaks["cuotas"][name] = maxima
        status, reason = quota_outcome(quota, maxima, reference["tipo"])
        results.append((comparison, quota, reference, maxima, status, reason))
    totals = {phase: calls[phase] * len(calendar[phase]) for phase in PHASES}
    daily_calls = {}
    for phase in PHASES:
        cycles_per_day = Counter(instant.date() for instant in calendar[phase])
        daily_calls[phase] = {day: count * calls[phase] for day, count in cycles_per_day.items()}
    return {
        "ciclos": cycles, "totales": totals, "maximos": peaks, "comparaciones": results,
        "llamadas_por_fecha": daily_calls,
    }


def evaluate_scenarios(record, source_records, tariffs):
    require_object(record, "escenarios", "fecha evidencia ventana hipotesis fuentes escenarios")
    require_date(record["fecha"], "fecha")
    require_choice(record["evidencia"], "evidencia", ("simulada",))
    require_array(record["hipotesis"], "hipotesis", nonempty=True)
    for index, hypothesis in enumerate(record["hipotesis"]):
        require_text(hypothesis, f"hipotesis[{index}]")
    window = record["ventana"]
    require_object(window, "ventana", "desde hasta hora_inventario_utc")
    for field in ("desde", "hasta"):
        require_date(window[field], f"ventana.{field}")
    hour = window["hora_inventario_utc"]
    require_text(hour, "ventana.hora_inventario_utc")
    if not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", hour):
        raise ValueError("ventana.hora_inventario_utc: usa HH:MM")
    start = datetime.combine(date.fromisoformat(window["desde"]), time.fromisoformat(hour), timezone.utc)
    end = datetime.combine(date.fromisoformat(window["hasta"]), time.max, timezone.utc)
    if end < start:
        raise ValueError("ventana.hasta: debe ser igual o posterior a desde")
    profiles = read_quota_profiles(record["fuentes"], source_records, tariffs)

    require_array(record["escenarios"], "escenarios", nonempty=True)
    seen = set()
    reports = []
    for index, scenario in enumerate(record["escenarios"]):
        path = f"escenarios[{index}]"
        require_object(scenario, path, "empresas intervalo hallazgos_por_empresa")
        companies = scenario["empresas"]
        require_count(companies, f"{path}.empresas")
        if companies not in (1, 5, 20):
            raise ValueError(f"{path}.empresas: usa 1, 5 o 20")
        if companies in seen:
            raise ValueError(f"{path}.empresas: escenario duplicado")
        seen.add(companies)
        interval = scenario["intervalo"]
        require_choice(interval, f"{path}.intervalo", (*INTERVAL_HOURS, "1 mes"))
        findings = scenario["hallazgos_por_empresa"]
        require_object(findings, f"{path}.hallazgos_por_empresa", "inventario novedades_por_mes")
        for field in ("inventario", "novedades_por_mes"):
            require_count(findings[field], f"{path}.hallazgos_por_empresa.{field}")
        calendar = {"inventario": [start], "seguimiento": list(followup_dates(start, end, interval))}
        loads = {
            source: model_source_load(calendar, companies, *profiles[source])
            for source in SOURCE_IDS
        }
        reports.append((scenario, len(calendar["seguimiento"]), loads))
    if seen != {1, 5, 20}:
        raise ValueError("escenarios: incluye las cargas de 1, 5 y 20 empresas")
    return reports


def validate_scenario_maxima(reports):
    for index, (scenario, _, loads) in enumerate(reports):
        path = f"escenarios[{index}]"
        require_object(scenario, path, "maximos")
        maxima = {source: load["maximos"] for source, load in loads.items()}
        if scenario["maximos"] != maxima:
            raise ValueError(f"{path}.maximos: no coincide con los máximos recalculados")


def print_quota_scenarios(record, reports, sources):
    window = record["ventana"]
    print(f"Demanda simulada del {window['desde']} al {window['hasta']} UTC, ambos días incluidos.")
    print("Hipótesis que debe validar el propietario")
    for hypothesis in record["hipotesis"]:
        print(f"- {hypothesis}")
    for source, profile in record["fuentes"].items():
        print(f"- {source} ({profile['modalidad']}) · {profile['validar']}")

    for scenario, followups, loads in reports:
        companies, interval = scenario["empresas"], scenario["intervalo"]
        findings = scenario["hallazgos_por_empresa"]
        print(f"\n{companies} {'empresa' if companies == 1 else 'empresas'} · cada {interval}")
        print(f"  Por empresa, 1 inventario y {followups} ciclos de seguimiento.")
        print(f"  Hipótesis por empresa, {findings['inventario']} hallazgos iniciales y "
              f"{findings['novedades_por_mes']} novedades al mes tras deduplicar.")
        for source, load in loads.items():
            totals, peaks = load["totales"], load["maximos"]
            access, coverage = sources[source]["acceso"]["estado"], sources[source]["cobertura"]["estado"]
            print(f"  {source} · acceso {access}, cobertura {coverage} · "
                  f"{totals['inventario']} llamadas iniciales y {totals['seguimiento']} de seguimiento; "
                  f"picos de {peaks['dia']['total']}/día y {peaks['mes']['total']}/mes.")
            for name, cycles in load["ciclos"].items():
                description = []
                for phase, cycle in cycles.items():
                    description.append(
                        f"{phase} {cycle['consultas']} consultas, {cycle['paginas']} páginas, "
                        f"{cycle['reintentos']} reintentos, {cycle['llamadas']} llamadas"
                    )
                print(f"    {name} por empresa y ciclo · " + " | ".join(description))
            for comparison, quota, reference, maxima, status, reason in load["comparaciones"]:
                demand = ", ".join(f"{period} = {amount}" for period, amount in maxima.items())
                demand = demand or "período sin definir"
                limit = "desconocido"
                if type(quota["limite"]) is int:
                    limit = str(quota["limite"])
                    if isinstance(quota["unidad"], str):
                        limit += f" {quota['unidad']}"
                details = f" · {reason}" if reason else ""
                if status == "excedida":
                    metric = comparison["metrica"]
                    if metric in ("llamadas", "creditos"):
                        if quota["periodo"] in ("segundo", "minuto", "10 minutos", "hora"):
                            details += f" por el lote simultáneo de {companies} empresas"
                        else:
                            details += f" por {companies} empresas con ciclos de {interval}"
                        details += f" y las páginas y reintentos de «{comparison['operacion']}»"
                        if metric == "creditos":
                            details += " que pueden consumir créditos"
                    elif metric == "resultados_por_pagina":
                        details += " por los resultados solicitados por página"
                    else:
                        details += " por el tamaño de página y las páginas por consulta"
                print(f"    {comparison['id']} ({reference['tipo']}, {reference['id']}) · "
                      f"cuota {status} · máximo {demand} · límite {limit}{details}")


def tariff_cost(tariff, quantity, divisor=1):
    amount, currency = tariff["importe"], tariff["moneda"]
    if isinstance(amount, dict) or (amount != 0 and isinstance(currency, dict)):
        return None
    return Decimal(amount) * quantity / divisor


@dataclass(frozen=True)
class BudgetLine:
    label: str
    tariff: dict
    quantity: int | Decimal = 1
    upper_quantity: int | Decimal | None = None
    divisor: int = 1

    def costs(self):
        upper = self.quantity if self.upper_quantity is None else self.upper_quantity
        return tariff_cost(self.tariff, self.quantity, self.divisor), tariff_cost(self.tariff, upper, self.divisor)


def known_subtotals(lines):
    totals = {}
    for line in lines:
        low, high = line.costs()
        currency = line.tariff["moneda"]
        if low is not None and isinstance(currency, str):
            previous_low, previous_high = totals.get(currency, (Decimal(0), Decimal(0)))
            totals[currency] = previous_low + low, previous_high + high
    return totals


def budget_number(value):
    number = format(Decimal(value), "f")
    return number.rstrip("0").rstrip(".") if "." in number else number


def budget_range(low, high):
    if low == high:
        return budget_number(low)
    return f"{budget_number(low)} a {budget_number(high)}"


def format_subtotals(lines):
    totals = known_subtotals(lines)
    return " · ".join(
        f"{budget_range(low, high)} {currency}" for currency, (low, high) in sorted(totals.items())
    ) or "Pendiente"


def budget_table_rows(lines):
    for line in lines:
        tariff = line.tariff
        low, high = line.costs()
        quantity = line.quantity if line.upper_quantity is None else line.upper_quantity
        if low is None:
            amount = unpriced_tariff(tariff)
        elif isinstance(tariff["moneda"], str):
            amount = f"{budget_range(low, high)} {tariff['moneda']}"
        else:
            amount = "0 sin cargo"
        yield f"| {line.label} | {budget_range(line.quantity, quantity)} | {amount} | `{tariff['id']}` |"


def unpriced_tariff(tariff):
    amount = tariff["importe"]
    if isinstance(amount, dict):
        return f"Pendiente. {amount['desconocido']}"
    currency = tariff["moneda"]
    if isinstance(currency, dict):
        return f"Pendiente. Importe publicado {budget_number(amount)}. {currency['desconocido']}"
    detail = tariff.get("motivo", "Confirmar aplicación a la configuración elegida.")
    return f"{budget_number(amount)} {currency} como referencia. {detail}"


def analysis_budget(candidates, tariffs):
    eligible = candidates * 4 // 5
    upper_attempts = eligible + (eligible + 9) // 10
    pages = (eligible + 4) // 5 * OCR_PAGES_PER_DOCUMENT
    lines = [
        BudgetLine("IA · tokens de entrada sin caché", tariffs["openai-gpt-6-luna-entrada"],
                   eligible * 2_000, upper_attempts * 3_000, TOKENS_PER_RATE),
        BudgetLine("IA · tokens de salida", tariffs["openai-gpt-6-luna-salida"],
                   eligible * 350, upper_attempts * 600, TOKENS_PER_RATE),
        BudgetLine("OCR local · páginas", tariffs["ocr-tesseract-5"], pages),
    ]
    return eligible, lines


def operating_budget(companies, phase, tariffs):
    storage = companies * BACKUP_GIB_PER_COMPANY
    lines = [BudgetLine(
        f"Copias · GiB almacenados sobre {BACKUP_INCLUDED_GIB} incluidos (uso {storage})",
        tariffs["copias-digitalocean-spaces-exceso"], max(storage - BACKUP_INCLUDED_GIB, 0),
    )]
    for service, volume in zip(("droplet", "spaces"), TRANSFER_GIB_PER_COMPANY[phase]):
        traffic = companies * volume
        base = tariffs[f"transferencia-digitalocean-{service}-cuota"]["cuota"]["limite"]
        lines.append(BudgetLine(
            f"Transferencia · {service}, GiB de salida sobre {base} incluidos (uso {budget_number(traffic)})",
            tariffs[f"transferencia-digitalocean-{service}-exceso"], max(traffic - base, 0),
        ))
    return lines


def budget_month(window):
    start = date.fromisoformat(window["desde"])
    end = date.fromisoformat(window["hasta"])
    month = end.replace(day=1)
    if end.day != monthrange(end.year, end.month)[1]:
        month = (month - timedelta(days=1)).replace(day=1)
    if month < start:
        raise ValueError("ventana: el presupuesto mensual requiere un mes calendario completo")
    return month


def google_legacy_line(daily_calls, tariffs):
    eligible = {day: count for day, count in daily_calls.items() if day < GOOGLE_LEGACY_END}
    if not eligible:
        return None
    quota = tariffs["google-custom-search-cuota"]["cuota"]["limite"]
    excess = sum(max(count - quota, 0) for count in eligible.values())
    return BudgetLine("Google legado · consultas excedentes", tariffs["google-custom-search-adicional"],
                      excess, divisor=1_000)


def render_budget(record, reports, catalog, sources):
    tariffs = {item["id"]: item for item in catalog["partidas"]}
    references = {item["id"]: item for item in catalog["referencias"]}
    month = budget_month(record["ventana"])
    month_label = month.strftime("%Y-%m")
    fixed = [BudgetLine(label, tariffs[id]) for label, id in BUDGET_FIXED]
    gitlab = tariffs["gitlab-premium"]
    gitlab_annual = tariff_cost(gitlab, 12)
    annual_note = (
        f"Si el usuario elige GitLab Premium, presupuestar {budget_number(gitlab_annual)} {gitlab['moneda']} "
        "por usuario y año de facturación."
        if gitlab_annual is not None else f"GitLab Premium se factura anualmente. {unpriced_tariff(gitlab)}"
    )
    pending_sources = [
        source for source in SOURCE_IDS
        if sources[source]["acceso"]["estado"] == "pendiente" or sources[source]["cobertura"]["estado"] == "pendiente"
    ]
    table_header = [
        "| Partida | Cantidad facturable o prevista | Importe estimado | ID de tarifa |",
        "|---|---:|---:|---|",
    ]
    output = [
        "# Etapa 1.12 · Presupuesto inicial y mensual", "",
        f"Tarifas documentales consultadas el {catalog['fecha']} y demanda simulada de 1.11. "
        f"El inventario se calcula el {record['ventana']['desde']} y el seguimiento recurrente usa "
        f"el último mes calendario completo de la ventana UTC ({month_label}).", "",
        "El subtotal calculable corresponde a una configuración de referencia antes de impuestos. "
        "Los importes sin precio o moneda confirmados y las opciones alternativas figuran aparte. "
        "Los ceros en USD y EUR corresponden a "
        "tarifas publicadas o consumo dentro de cuota en la hipótesis indicada. Cada moneda se conserva por separado.", "",
        f"Acceso o cobertura pendiente en las fichas actuales: {', '.join(pending_sources) or 'ninguna'}. "
        "El cálculo usa documentos y escenarios locales. El consumo y los cargos reales quedan por medir en piloto.", "",
        "## Supuestos del cálculo", "",
        "- **Arranque.** Un mes de servidor y copias más el consumo del inventario. "
        f"El lote inicial de IA y OCR se suma solo si se acepta. Ante rechazo, el inventario queda consultable y el "
        f"gasto de análisis inicial es cero. El seguimiento de {month_label} se presupuesta por separado.",
        "- **Instalación de referencia.** Un Droplet Basic con Docker Compose sobre Linux y una suscripción a "
        "Spaces Standard para copias de PostgreSQL y configuración recuperable. Se usa el tope mensual del "
        "servidor y las cuotas mensuales completas como hipótesis. Falta definir alojamiento, retención, "
        "fecha de alta, prorrateo, e impuestos de la cuenta.",
        "- **Fuentes.** El presupuesto base usa las modalidades gratuitas disponibles para el alcance de cada cuenta. "
        "El usuario puede añadir su propia cuenta de pago por fuente según su presupuesto. "
        "La carga de 1.11 sirve de referencia de demanda y también contempla operaciones de planes pagos. "
        "En GitLab Free la búsqueda básica de código se limita al proyecto. Quedan pendientes el acceso a Shodan "
        "para la lectura prevista y el mecanismo aplicable de búsqueda automatizada de Google.",
        "- **Google.** La variante legada es solo para clientes existentes con acceso y facturación autorizada, "
        f"hasta el {GOOGLE_LEGACY_END.isoformat()} (excluido). Se usa la cuota incluida por día y se estima el precio "
        "por millar de forma proporcional. El día del inventario se calcula como lote independiente. "
        "Quedan por confirmar las reglas de redondeo y el mecanismo de búsqueda para toda la web.",
        "- **IA.** GPT-6 Luna, Responses API Standard global, texto y entradas sin caché. Del volumen deduplicado "
        "de 1.11, el 80 % redondeado hacia abajo se supone elegible; el resto queda pendiente de contenido o permiso. "
        "El rango usa de 2 000 a 3 000 tokens de entrada y de 350 a 600 de salida por intento, incluidos prompt, "
        "fragmentación y resúmenes intermedios. El extremo alto reserva un reintento completo por cada diez "
        "elementos elegibles, redondeado hacia arriba. El modelo y los datos permitidos se deciden en etapa 6. "
        "GPT-6.2 Sol queda como referencia para la comparación de calidad.",
        f"- **OCR.** Se estima que hasta uno de cada cinco elementos elegibles necesita {OCR_PAGES_PER_DOCUMENT} "
        "páginas, redondeando el número de elementos hacia arriba. Tesseract 5 local tiene costo de licencia cero. "
        "CPU, memoria y temporales se imputan a infraestructura. Las páginas y orígenes sujetos a aprobación siguen pendientes.",
        f"- **Copias y transferencia.** {BACKUP_GIB_PER_COMPANY} GiB de copias por empresa, "
        f"con {BACKUP_INCLUDED_GIB} GiB incluidos en Spaces Standard. Se supone salida a Internet por empresa "
        "desde Droplet y desde Spaces de "
        + " y ".join(
            f"{budget_number(usage[0])} / {budget_number(usage[1])} GiB en {phase}"
            for phase, usage in TRANSFER_GIB_PER_COMPANY.items()
        )
        + ". Los excesos son el consumo sobre la cuota de cada servicio y período.", "",
        "[Supuestos y cuotas de 1.11](escenarios.json) · [Catálogo de 1.10](tarifas.json) · "
        "[Casos A04 y A05](../etapa-0/casos-ia.md) · [Decisiones de etapa 0](../etapa-0/decisiones.md)", "",
        "## Costos fijos de referencia", "",
        *table_header, *budget_table_rows(fixed), "",
        f"**Subtotal fijo de arranque y mensual** · {format_subtotals(fixed)}. "
        "Las fuentes gratuitas incluidas aportan 0 de suscripción. El importe en USD corresponde al servidor y las copias "
        "de referencia.", "",
        "## Decisiones y partidas pendientes", "",
        "- Aprobar cuenta, cobertura y gasto por fuente. Confirmar plan y moneda de Shodan. "
        "Resolver los excesos de tasa y créditos de 1.11 antes de fijar cadencia o cambiar de plan.",
        "- Elegir equipo local o servidor, política de copias y acceso privado. Confirmar capacidad, consumo, "
        "transferencia, fiscalidad y cualquier servicio adicional. Costos locales de equipo y energía pendientes.",
        "- Aceptar o rechazar el lote inicial. Aprobar los datos enviados a IA y elegir proveedor, modelo y "
        "techo mensual de IA/OCR, global o por empresa, o decidir operar sin ese límite. "
        "Confirmar techos separados para fuentes y operación.", "",
        "| Partida con precio pendiente | Motivo registrado |",
        "|---|---|",
    ]
    for id in BUDGET_PENDING_TARIFFS:
        tariff = tariffs[id]
        output.append(f"| {tariff['proveedor']} · {tariff['plan']} | {unpriced_tariff(tariff)} |")

    output.extend([
        "", "## Planes de pago opcionales", "",
        "Cada partida se evalúa por separado y se añade al presupuesto al optar por esa cuenta. "
        "El catálogo incluye otras opciones y sus condiciones. " + annual_note, "",
        "| Proveedor y plan | Unidad de cobro | Importe o decisión pendiente |",
        "|---|---|---|",
    ])
    for id in BUDGET_OPTIONAL_TARIFFS:
        tariff = tariffs[id]
        unit = tariff["unidad"]
        output.append(
            f"| {tariff['proveedor']} · {tariff['plan']} | {unit if isinstance(unit, str) else 'Pendiente'} | "
            f"{unpriced_tariff(tariff)} |"
        )

    selected_ids = set(BUDGET_PENDING_TARIFFS + BUDGET_OPTIONAL_TARIFFS)
    selected_ids.update(line.tariff["id"] for line in fixed)
    selected_ids.update((
        "google-custom-search-cuota", "shodan-membership-cuota",
        "transferencia-digitalocean-droplet-cuota", "transferencia-digitalocean-spaces-cuota",
    ))
    for scenario, _, loads in reports:
        companies, interval = scenario["empresas"], scenario["intervalo"]
        findings = scenario["hallazgos_por_empresa"]
        eligible_initial, initial_ai = analysis_budget(companies * findings["inventario"], tariffs)
        eligible_month, monthly_ai = analysis_budget(companies * findings["novedades_por_mes"], tariffs)
        initial = operating_budget(companies, "inventario", tariffs)
        monthly = operating_budget(companies, "seguimiento", tariffs)
        initial_base = [*fixed, *initial]
        initial_accepted = [*initial_base, *initial_ai]
        recurring = [*fixed, *monthly, *monthly_ai]
        google_calls = loads["google"]["llamadas_por_fecha"]
        initial_google = google_legacy_line(google_calls["inventario"], tariffs)
        monthly_google_calls = {day: count for day, count in google_calls["seguimiento"].items()
                                if day.replace(day=1) == month}
        monthly_google = google_legacy_line(monthly_google_calls, tariffs)
        google_lines = [line for line in (initial_google, monthly_google) if line is not None]
        shodan_calls = loads["shodan"]["llamadas_por_fecha"]
        credit_factor = record["fuentes"]["shodan"]["operaciones"]["busqueda"]["creditos_por_llamada"]
        shodan_initial = credit_factor * sum(shodan_calls["inventario"].values())
        shodan_month = credit_factor * sum(
            count for day, count in shodan_calls["seguimiento"].items()
            if day.replace(day=1) == month
        )
        credit_limit = tariffs["shodan-membership-cuota"]["cuota"]["limite"]
        selected_ids.update(line.tariff["id"] for line in [*initial_accepted, *recurring, *google_lines])
        output.extend([
            "", f"## {companies} {'empresa' if companies == 1 else 'empresas'} · intervalo {interval}", "",
            "| Período | Subtotal conocido de variables | Subtotal calculable con fijos |",
            "|---|---:|---:|",
            f"| Arranque sin análisis inicial | {format_subtotals(initial)} | {format_subtotals(initial_base)} |",
            f"| Arranque si se acepta el análisis inicial | {format_subtotals([*initial, *initial_ai])} "
            f"| {format_subtotals(initial_accepted)} |",
            f"| Seguimiento mensual con análisis elegible | {format_subtotals([*monthly, *monthly_ai])} "
            f"| {format_subtotals(recurring)} |", "",
            f"Inventario de {companies * findings['inventario']} hallazgos, {eligible_initial} elegibles y "
            f"{companies * findings['inventario'] - eligible_initial} pendientes de contenido o permiso. "
            f"Seguimiento de {companies * findings['novedades_por_mes']} novedades estimadas, con "
            f"{eligible_month} en la estimación y {companies * findings['novedades_por_mes'] - eligible_month} "
            "a la espera de contenido o permiso.", "",
            f"La carga de referencia de Shodan estima {shodan_initial} créditos de inventario y {shodan_month} "
            f"en seguimiento mensual, frente a {credit_limit} créditos mensuales de la opción Membership. "
            "El alcance gratuito para esta carga queda pendiente.", "",
            "### Arranque · consumo", "",
            *table_header, *budget_table_rows(initial), "",
            "### Arranque · análisis solo si se acepta", "",
            *table_header, *budget_table_rows(initial_ai), "",
            "### Seguimiento mensual · consumo", "",
            *table_header, *budget_table_rows([*monthly, *monthly_ai]), "",
            "### Búsqueda legada de Google si se autoriza", "",
        ])
        for label, line in (("Arranque", initial_google), ("Seguimiento mensual", monthly_google)):
            if line is None:
                output.append(f"- **{label}.** Sin demanda dentro de la vigencia documentada.")
            else:
                amount, _ = line.costs()
                cost = (
                    unpriced_tariff(line.tariff) if amount is None else
                    f"{budget_number(amount)} {line.tariff['moneda']} adicionales al subtotal."
                )
                output.append(
                    f"- **{label}.** {line.quantity} consultas excedentes. {cost} "
                    f"Se aplica `{line.tariff['id']}`."
                )
    output.extend(["", "## Tarifas de referencia", "",
                   "| ID | Fecha | Unidad de cobro | Referencia oficial |", "|---|---|---|---|"])
    for tariff in catalog["partidas"]:
        if tariff["id"] in selected_ids:
            reference = references[tariff["referencia"]]
            unit = tariff["unidad"]
            output.append(
                f"| `{tariff['id']}` | {tariff['fecha']} | "
                f"{unit if isinstance(unit, str) else 'Pendiente'} | "
                f"[{tariff['proveedor']}]({reference['referencia']}) |"
            )
    return "\n".join(output) + "\n"


def reject_duplicate_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"clave JSON duplicada: {key}")
        result[key] = value
    return result


def reject_non_json_number(value):
    raise ValueError(f"valor numérico inválido en JSON: {value}")


def read_json(path):
    return json.loads(
        path.read_text(encoding="utf-8"),
        object_pairs_hook=reject_duplicate_keys,
        parse_float=Decimal,
        parse_constant=reject_non_json_number,
    )


def read_quota_inputs():
    path = TARIFFS_PATH
    try:
        tariffs = read_json(path)
        validate_tariff_catalog(tariffs)
        sources = {}
        for source in SOURCE_IDS:
            path = SOURCE_DIR / f"{source}.json"
            sources[source] = read_json(path)
            validate_source(sources[source], source)
    except (OSError, ValueError, InvalidOperation) as error:
        raise ValueError(f"{path.name}: {error}") from error
    return sources, tariffs


def build_budget_report():
    try:
        record = read_json(SCENARIOS_PATH)
        sources, tariffs = read_quota_inputs()
        reports = evaluate_scenarios(record, sources, tariffs)
        validate_scenario_maxima(reports)
    except (OSError, ValueError, InvalidOperation) as error:
        raise ValueError(f"{SCENARIOS_PATH.name}: {error}") from error
    try:
        return render_budget(record, reports, tariffs, sources)
    except KeyError as error:
        raise ValueError(f"falta una tarifa o supuesto requerido {error}") from error


def markdown_table(markdown, columns):
    def cells(line):
        return tuple(cell.strip() for cell in line.strip().strip("|").split("|"))

    lines = markdown.splitlines()
    headers = [index for index, line in enumerate(lines) if line.startswith("|") and cells(line) == columns]
    if len(headers) != 1:
        raise ValueError(f"se esperaba una tabla con columnas {', '.join(columns)}")
    separator_index = headers[0] + 1
    separator = cells(lines[separator_index]) if separator_index < len(lines) else ()
    if len(separator) != len(columns) or not all(re.fullmatch(r":?-{3,}:?", cell) for cell in separator):
        raise ValueError("separador de tabla Markdown inválido")
    rows = []
    for line in lines[separator_index + 1:]:
        if not line.startswith("|"):
            break
        values = cells(line)
        if len(values) != len(columns) or not all(values):
            raise ValueError("fila de tabla incompleta o con columnas de más")
        rows.append(dict(zip(columns, values)))
    return rows


def markdown_link(value):
    match = re.fullmatch(r"\[([^\[\]]+)\]\(([^()\s]+)\)", value)
    if match is None:
        raise ValueError("se esperaba un enlace Markdown al registro")
    return match.groups()


def read_close_decisions(markdown):
    prereq = None
    connector = None
    scope = {}
    for row in markdown_table(markdown, CLOSE_COLUMNS):
        source, kind, status = row["Fuente"], row["Tipo"], row["Estado"]
        if kind == "cierre 0.7" and source == "etapa-0" and prereq is None:
            require_choice(status, "cierre 0.7", ("pendiente", "aprobado"))
            prereq = row
        elif kind == "primer conector" and source in SOURCE_IDS and connector is None:
            require_choice(status, "primer conector", ("candidato", "aprobado"))
            connector = row
        elif kind == "alcance" and source in SOURCE_IDS and source not in scope:
            require_choice(status, f"{source}, alcance", ("pendiente", "conforme", "excepción aprobada"))
            scope[source] = row
        else:
            raise ValueError(f"{source}, {kind}: decisión duplicada o desconocida")
    if prereq is None or connector is None:
        raise ValueError("se requiere una decisión de cierre 0.7 y una del primer conector")
    missing = [source for source in SOURCE_IDS if source not in scope]
    if missing:
        raise ValueError(f"faltan decisiones de alcance para {', '.join(missing)}")
    return prereq, connector, scope


def matrix_blockers(markdown, sources):
    rows = markdown_table(markdown, MATRIX_COLUMNS)
    if len(rows) != len(SOURCE_IDS) or {row["Fuente"] for row in rows} != set(SOURCE_IDS):
        raise ValueError("se requiere una fila por cada una de las ocho fuentes")
    blockers = []
    for row in rows:
        source = row["Fuente"]
        try:
            _, target = markdown_link(row["Ficha"])
            if target != f"fuentes/{source}.json":
                raise ValueError("el enlace debe apuntar a la ficha de esta fuente")
        except ValueError as error:
            blockers.append(f"matriz.md, {source}: {error}")
        if source in sources:
            for column in ("Acceso", "Cobertura"):
                status = row[column].split(" · ", 1)[0]
                if status != sources[source][column.lower()]["estado"]:
                    blockers.append(f"matriz.md, {source}: el estado de {column.lower()} difiere de la ficha")
    return blockers


def project_relative_link(target, base_file, root):
    parsed = urlsplit(target)
    if parsed.scheme or parsed.netloc or parsed.query or parsed.path.startswith("/"):
        raise ValueError("se esperaba una referencia local relativa al proyecto")
    path = (base_file.parent / parsed.path).resolve() if parsed.path else base_file.resolve()
    if not path.is_relative_to(root.resolve()):
        raise ValueError("la referencia sale del proyecto")
    return path, parsed.fragment


def check_owner_receipt(link, source, subject, decisions_path, root):
    _, target = markdown_link(link)
    path, anchor = project_relative_link(target, decisions_path, root)
    if path.suffix != ".md" or not re.fullmatch(r"[a-z0-9-]+", anchor):
        raise ValueError("el enlace debe identificar un registro Markdown de aprobación")
    records = re.findall(
        rf"^### {re.escape(anchor)}[ \t]*\n(.*?)(?=^#{{1,3}} |\Z)",
        path.read_text(encoding="utf-8"), re.MULTILINE | re.DOTALL,
    )
    if len(records) != 1:
        raise ValueError("no se encontró un registro de aprobación único con ese ancla")
    lines = records[0].strip().splitlines()
    fields = lines[0].split(" · ") if lines else []
    if len(fields) != 4 or fields[0] != "Propietario" or fields[2:] != [source, subject]:
        raise ValueError(f"el registro debe atribuir al propietario la aprobación de {subject} para {source}")
    require_date(fields[1], "fecha de aprobación")
    if not any(line.strip() and line.strip() != "—" for line in lines[1:]):
        raise ValueError("falta el texto de la decisión del propietario")


def check_live_receipt(link, allowed_ids, references, decisions_path, root):
    reference_id, target = markdown_link(link)
    if reference_id not in allowed_ids or references[reference_id]["tipo"] != "en vivo":
        raise ValueError("el enlace debe identificar evidencia en vivo de esta comprobación en la ficha")
    recorded = references[reference_id]["referencia"]
    if urlsplit(recorded).scheme in ("http", "https"):
        if target != recorded:
            raise ValueError("el enlace no coincide con la evidencia en vivo de la ficha")
        return
    expected = project_relative_link(recorded, root / "LINEAMIENTOS_Y_PLAN.md", root)
    if project_relative_link(target, decisions_path, root) != expected or not expected[0].is_file():
        raise ValueError("el enlace debe apuntar al registro en vivo disponible en el proyecto")


def decision_blockers(decisions, sources, decisions_path, root):
    prereq, connector, scope = decisions
    blockers = []

    def approval(row, column, subject, context):
        if row[column] == "—":
            blockers.append(f"{context}: falta aprobación registrada del propietario")
            return False
        try:
            check_owner_receipt(row[column], row["Fuente"], subject, decisions_path, root)
        except (OSError, ValueError) as error:
            blockers.append(f"{context}: falta aprobación registrada del propietario ({error})")
            return False
        return True

    if prereq["Estado"] == "aprobado":
        approval(prereq, "Referencia de aprobación", "cierre 0.7", "Etapa 0")
    else:
        blockers.append("Etapa 0: falta aprobación registrada del alcance y cierre de 0.7")

    approved_exceptions = set()
    for source, row in scope.items():
        context = f"{source}, alcance"
        evidence = sources.get(source)
        if row["Estado"] == "excepción aprobada":
            if approval(row, "Referencia de aprobación", "excepción de alcance", context):
                approved_exceptions.add(source)
        elif row["Estado"] == "pendiente":
            blockers.append(f"{context}: {row['Decisión']}")
        elif evidence is None or (
            evidence["acceso"]["estado"] != "probado" or evidence["cobertura"]["estado"] != "probado"
        ):
            blockers.append(f"{context}: falta cobertura comprobada o una excepción aprobada")

    source = connector["Fuente"]
    context = f"{source}, primer conector"
    if connector["Estado"] == "aprobado":
        approval(connector, "Referencia de aprobación", "primer conector", context)
    else:
        blockers.append(f"{context}: pendiente de elección por el propietario. {connector['Decisión']}")
    approval(connector, "Aceptación del costo", "aceptación del costo", f"{source}, costo del conector")

    if source in sources:
        evidence = sources[source]
        references = {item["id"]: item for item in evidence["referencias"]}
        access = evidence["acceso"]
        coverage = evidence["cobertura"]
        coverage_useful = coverage["estado"] == "probado" or (
            coverage["estado"] == "restringido" and source in approved_exceptions
        )
        found_ids = [item["evidencia"] for item in coverage["observada"] if item["resultado"] == "encontrado"]
        for proven, column, allowed_ids, description in (
            (access["estado"] == "probado", "Prueba de acceso", access["evidencia"], "acceso"),
            (coverage_useful, "Prueba de cobertura", found_ids, "cobertura útil"),
        ):
            if not proven:
                blockers.append(f"{context}: falta prueba en vivo de {description}")
                continue
            try:
                check_live_receipt(connector[column], allowed_ids, references, decisions_path, root)
            except (OSError, ValueError) as error:
                blockers.append(f"{context}: falta enlace válido a la prueba en vivo de {description} ({error})")
    return blockers


def close_stage(root):
    folder = root / "docs" / "etapa-1"
    blockers = []
    unavailable = object()

    def read(path, reader):
        try:
            return reader(path)
        except (OSError, ValueError, InvalidOperation) as error:
            detail = "archivo ausente" if isinstance(error, FileNotFoundError) else str(error)
            blockers.append(f"{path.relative_to(root)}: {detail}")
            return unavailable

    def read_markdown(path):
        return path.read_text(encoding="utf-8")

    sources = {}
    for source in SOURCE_IDS:
        ficha = read(folder / "fuentes" / f"{source}.json", read_json)
        if ficha is not unavailable:
            try:
                validate_source(ficha, source)
                sources[source] = ficha
            except ValueError as error:
                blockers.append(f"{source}.json: {error}")

    for name in ("alcance.md", "decisiones.md", "pruebas-fuentes.md"):
        read(folder.parent / "etapa-0" / name, read_markdown)

    matrix = read(folder / "matriz.md", read_markdown)
    if matrix is not unavailable:
        try:
            blockers.extend(matrix_blockers(matrix, sources))
        except ValueError as error:
            blockers.append(f"matriz.md: {error}")

    tariffs = read(folder / "tarifas.json", read_json)
    scenarios = read(folder / "escenarios.json", read_json)
    saved_budget = read(folder / "presupuesto.md", read_markdown)
    if all(value is not unavailable for value in (tariffs, scenarios, saved_budget)):
        try:
            validate_tariff_catalog(tariffs)
            if len(sources) != len(SOURCE_IDS):
                raise ValueError("faltan fichas válidas para auditar la estimación")
            reports = evaluate_scenarios(scenarios, sources, tariffs)
            validate_scenario_maxima(reports)
            if saved_budget != render_budget(scenarios, reports, tariffs, sources):
                raise ValueError("la estimación fechada guardada difiere de la recalculada")
        except (KeyError, ValueError, InvalidOperation) as error:
            blockers.append(f"presupuesto de etapa 1: {error}")

    decisions_path = folder / "decisiones.md"
    markdown = read(decisions_path, read_markdown)
    candidate = None
    if markdown is not unavailable:
        try:
            decisions = read_close_decisions(markdown)
            candidate = decisions[1]
            blockers.extend(decision_blockers(decisions, sources, decisions_path, root))
        except ValueError as error:
            blockers.append(f"decisiones.md: {error}")

    if blockers:
        print("Etapa 1 pendiente.")
        if candidate:
            print(f"Primer conector · {candidate['Fuente']} ({candidate['Estado']})")
        for blocker in blockers:
            print(f"- {blocker}")
        return 1
    print(f"Etapa 1 cerrada. Primer conector aprobado · {candidate['Fuente']}")
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description="Valida evidencia, tarifas, cuotas o presupuesto de la etapa 1.")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument(
        "--source", choices=SOURCE_IDS, metavar="ID",
        help=f"ID de la fuente ({', '.join(SOURCE_IDS)})",
    )
    mode.add_argument("--tariffs", action="store_true", help="valida el catálogo de tarifas")
    mode.add_argument("--quotas", action="store_true", help="recalcula escenarios y contrasta cuotas")
    mode.add_argument("--budget", action="store_true", help="recalcula y audita el presupuesto Markdown")
    mode.add_argument("--close", action="store_true", help="comprueba evidencia y aprobaciones del cierre")
    args = parser.parse_args(argv)
    if args.close:
        return close_stage(PROJECT_DIR)
    if args.budget:
        path, kind = BUDGET_PATH, "informe de presupuesto ausente"
    elif args.quotas:
        path, kind = SCENARIOS_PATH, "archivo de escenarios ausente"
    elif args.tariffs:
        path, kind = TARIFFS_PATH, "catálogo ausente"
    else:
        path, kind = SOURCE_DIR / f"{args.source}.json", "ficha ausente"
    try:
        if args.budget:
            saved_report = path.read_text(encoding="utf-8")
            calculated_report = build_budget_report()
            if saved_report != calculated_report:
                raise ValueError("el informe guardado difiere del presupuesto recalculado")
            print(calculated_report, end="")
            return 0
        record = read_json(path)
        if args.quotas:
            sources, tariffs = read_quota_inputs()
            reports = evaluate_scenarios(record, sources, tariffs)
            validate_scenario_maxima(reports)
        elif args.tariffs:
            validate_tariff_catalog(record)
        else:
            validate_source(record, args.source)
    except FileNotFoundError:
        print(f"{path.name}: {kind} en {path.parent}", file=sys.stderr)
        return 1
    except UnicodeError:
        print(f"{path.name}: se esperaba un archivo en UTF-8", file=sys.stderr)
        return 1
    except json.JSONDecodeError as error:
        print(f"{path.name}: JSON inválido en línea {error.lineno}, columna {error.colno}", file=sys.stderr)
        return 1
    except InvalidOperation:
        print(f"{path.name}: el JSON contiene un número fuera del rango admitido", file=sys.stderr)
        return 1
    except (OSError, ValueError) as error:
        print(f"{path.name}: {error}", file=sys.stderr)
        return 1

    if args.quotas:
        print_quota_scenarios(record, reports, sources)
    elif args.tariffs:
        items = record["partidas"]
        pending = sum(item["estado"] == "pendiente" for item in items)
        print(f"{path.name}: catálogo válido ({len(items)} partidas, {pending} pendientes)")
    else:
        print(
            f"{path.name}: ficha válida (acceso: {record['acceso']['estado']}, "
            f"cobertura: {record['cobertura']['estado']}, estado: {record['estado']})"
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
