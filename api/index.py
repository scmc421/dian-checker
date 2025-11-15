from flask import Flask, request, render_template_string, jsonify, send_file
import re
import io
import json
from werkzeug.utils import secure_filename

app = Flask(__name__)

REQUIRED = {
    "factura_comercial": {
        "invoice_number","invoice_date","lugar_expedicion","vendedor_nombre",
        "vendedor_direccion","comprador_nombre","comprador_direccion",
        "descripcion_mercancia","cantidad","precio_unitario","precio_total",
        "moneda_transaccion","condiciones_entrega_incoterm","factura_original",
        "factura_sin_enmendaduras","idioma_factura","requiere_traduccion",
        "contiene_descuentos","valor_descuentos","contiene_gastos_transporte",
        "valor_gastos_transporte","contiene_seguro","valor_seguro",
        "contiene_comisiones","valor_comisiones",
        "notas_debito_credito_relacionadas"
    },
    "producto_facturado": {
        "sku","description","quantity","unit_of_measurement","unit_price",
        "net_value_per_item","currency","hs_code","weight","batch_or_lot_number",
        "number_of_packages_boxes","brand","model","production_date",
        "expiration_date","cold_chain_required","storage_temperature",
        "package_type","gross_weight","net_weight","origin_establishment_number"
    },
    "remesa": {
        "shipment_id","carrier","container_number","seal_number","departure_date",
        "arrival_date","bill_of_lading_number","booking_number","package_count",
        "total_gross_weight","total_net_weight","temperature_control",
        "container_type","insurance_policy_number"
    },
    "exportador": {
        "exporter_id","exporter_name","exporter_address","exporter_tax_id",
        "exporter_contact","exporter_country","exporter_phone","exporter_email",
        "exporter_registration_number"
    },
    "importador": {
        "importer_id","importer_name","importer_address","importer_tax_id",
        "importer_contact","importer_country","importer_phone","importer_email",
        "rfi_or_permit_number"
    },
    "pago": {
        "payment_id","payment_terms","payment_currency","payment_method",
        "payment_due_date","bank_name","bank_account_number","swift_code",
        "intermediary_bank","monto_pagado","fecha_pago","tipo_cambio_aplicado",
        "valor_en_usd"
    },
    "dav": {
        "dav_id","condiciones_entrega","precio_neto_factura","pagos_indirectos",
        "descuentos_retroactivos","otros_ajustes","precio_pagado_o_por_pagar",
        "moneda_original","conversion_a_usd"
    },
    "declaracion_importacion": {
        "import_declaration_id","fecha_presentacion","numero_factura",
        "fecha_factura","valor_en_aduana","modalidad_importacion","pais_origen",
        "pais_procedencia","valor_fob","valor_flete","valor_seguro",
        "otros_gastos","tributos_liquidados","codigo_subpartida",
        "canal_seleccionado"
    }
}

create_table_re = re.compile(r'CREATE\s+TABLE\s+[`"]?([A-Za-z0-9_]+)[`"]?\s*\((.*?)\)\s*;', re.S | re.I)
insert_into_re = re.compile(r'INSERT\s+INTO\s+[`"]?([A-Za-z0-9_]+)[`"]?\s*\((.*?)\)\s*VALUES', re.S | re.I)

def normalize_name(name: str) -> str:
    return re.sub(r'[^a-z0-9_]', '_', name.strip().lower())

def parse_columns_from_create(body: str):
    cols = set()
    parts = re.split(r',\s*(?![^()]*\))', body)
    for p in parts:
        m = re.match(r'\s*[`"]?([A-Za-z0-9_]+)[`"]?\s+', p.strip())
        if m:
            cols.add(normalize_name(m.group(1)))
    return cols

def parse_sql_schema(sql_text: str):
    tables = {}
    for m in create_table_re.finditer(sql_text):
        tname = normalize_name(m.group(1))
        body = m.group(2)
        cols = parse_columns_from_create(body)
        tables[tname] = cols
    for m in insert_into_re.finditer(sql_text):
        tname = normalize_name(m.group(1))
        cols_raw = m.group(2)
        cols = [c.strip().strip('`" ') for c in cols_raw.split(',')]
        if cols:
            tables.setdefault(tname, set()).update([normalize_name(c) for c in cols if c])
    return tables

ENTITY_KEYWORDS = {
    "factura_comercial": ["invoice","factura","facturas","invoice_comercial","factura_comercial"],
    "producto_facturado": ["product","producto","items","detalle","line_items","item"],
    "remesa": ["shipment","remesa","envio","shipping"],
    "exportador": ["exporter","exportador","supplier"],
    "importador": ["importer","importador","customer","buyer"],
    "pago": ["payment","pago","payments"],
    "dav": ["dav","andina","declaracion_andina"],
    "declaracion_importacion": ["declaracion_importacion","import_declaration","declaration"]
}

def map_tables_to_entities(tables: dict):
    mapping = {}
    for entity, keys in ENTITY_KEYWORDS.items():
        found = None
        for tname in tables.keys():
            for k in keys:
                if k in tname:
                    found = tname
                    break
            if found:
                break
        if found:
            mapping[entity] = (found, tables[found])
    for entity in REQUIRED.keys():
        if entity in mapping:
            continue
        best = (None, 0)
        for tname, cols in tables.items():
            score = len(cols & REQUIRED[entity])
            if score > best[1]:
                best = (tname, score)
        if best[1] >= 1:
            mapping[entity] = (best[0], tables[best[0]])
    return mapping

def compare_schema_to_requirements(tables: dict):
    mapping = map_tables_to_entities(tables)
    report = {}
    for entity, required_cols in REQUIRED.items():
        table_info = mapping.get(entity)
        if not table_info:
            report[entity] = {
                "found_table": None,
                "present_columns": [],
                "missing_columns": sorted(list(required_cols))
            }
        else:
            tname, cols = table_info
            present = set(cols)
            normalized_present = set(present)
            missing = set(required_cols) - normalized_present
            still_missing = set()
            for req in missing:
                req_tokens = set(req.split('_'))
                matched = False
                for p in normalized_present:
                    p_tokens = set(p.split('_'))
                    if req_tokens & p_tokens:
                        matched = True
                        break
                if not matched:
                    still_missing.add(req)
            report[entity] = {
                "found_table": tname,
                "present_columns": sorted(list(present)),
                "missing_columns": sorted(list(still_missing))
            }
    return report

INDEX_HTML = """
<!doctype html>
<title>DIAN Schema Checker</title>
<h2>DIAN Requirements Checker</h2>
<form method=post action="/analyze" enctype=multipart/form-data>
  <label>1) DIAN DB SQL (schema .sql):</label><br>
  <input type=file name=dian_sql required><br><br>
  <label>2) JSON -> SQL (schema de tu factura, .sql):</label><br>
  <input type=file name=json_sql required><br><br>
  <button type=submit>Analizar</button>
</form>
"""

@app.route("/", methods=["GET"])
def index():
    return render_template_string(INDEX_HTML)

@app.route("/analyze", methods=["POST"])
def analyze():
    dian_f = request.files.get("dian_sql")
    json_f = request.files.get("json_sql")
    if not dian_f or not json_f:
        return "Sube ambos archivos SQL.", 400

    dian_sql = dian_f.read().decode('utf-8', errors='ignore')
    json_sql = json_f.read().decode('utf-8', errors='ignore')

    dian_tables = parse_sql_schema(dian_sql)
    json_tables = parse_sql_schema(json_sql)

    report = compare_schema_to_requirements(json_tables)
    report_json = json.dumps(report, indent=2, ensure_ascii=False)

    html = "<h2>Informe de cumplimiento DIAN</h2>"
    for entity, data in report.items():
        html += f"<h3>{entity}</h3>"
        if not data['found_table']:
            html += "<p><b>No se encontró tabla relacionada.</b></p>"
        else:
            html += f"<p>Tabla: <b>{data['found_table']}</b></p>"
        html += "<p><b>Faltantes:</b></p><ul>"
        for m in data["missing_columns"]:
            html += f"<li>{m}</li>"
        html += "</ul>"
    html += "<hr><pre>{}</pre>".format(report_json)

    return html

if __name__ == "__main__":
    app.run(debug=True, port=5000)
