"""Generate a local Power BI project from the accepted aggregate exports."""

from pathlib import Path
import csv
import json

from phase04_model import SNAPSHOT, model, model_diagram, measures
from phase04_pages import BLUE, NAVY, ORANGE, PAPER, ROOT_SCHEMA, TEAL, TEXT, pages
from phase04_checks import build_checks

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "data" / "v2" / "phase04"
EXPORT = ROOT / "data" / "v2" / "phase03" / SNAPSHOT
NAME = "ecommerce_behavior_v2"


def json_file(path, body):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(body,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")


def validate_model(database, report_pages):
    table_fields = {}
    for table in database["model"]["tables"]:
        table_fields[table["name"]] = ({col["name"] for col in table["columns"]},
                                       {m["name"] for m in table.get("measures",[])})
    for rel in database["model"]["relationships"]:
        assert rel["fromColumn"] in table_fields[rel["fromTable"]][0]
        assert rel["toColumn"] in table_fields[rel["toTable"]][0]
    for page in report_pages:
        for visual in page.items.values():
            position = visual["position"]
            assert 0 <= position["x"] and position["x"]+position["width"] <= 1600
            assert 0 <= position["y"] and position["y"]+position["height"] <= 1000
            query=visual["visual"].get("query",{})
            fields=[b["field"] for role in query.get("queryState",{}).values() for b in role["projections"]]
            fields.extend(s["field"] for s in query.get("sortDefinition",{}).get("sort",[]))
            for exp in fields:
                kind, inner=next(iter(exp.items()))
                table=inner["Expression"]["SourceRef"]["Entity"]
                assert inner["Property"] in table_fields[table][kind=="Measure"], (visual["name"],table,inner)


def verify_exports():
    def load(name):
        return json.loads((EXPORT/name).read_text(encoding="utf-8"))
    config=load("run_config.json")
    assert config["parameters"]["snapshot_id"]==SNAPSHOT
    status, expected, committed = config["ledger"][:3]
    assert status == "complete" and expected > 0 and committed == expected
    assert all(load(name)["status"]=="passed" for name in ("parquet_reconciliation.json","fact_integrity.json"))
    tables={}
    for filename in sorted(EXPORT.glob("*.csv")):
        with filename.open(encoding="utf-8-sig") as f:
            rows=list(csv.DictReader(f))
        assert rows, filename
        assert "user_id" not in rows[0], filename
        if "snapshot_id" in rows[0]:
            assert all(row["snapshot_id"]==SNAPSHOT and row["scope"]==config["sample_scope"] for row in rows), filename
        tables[filename.name]=rows
    return {"run_config":config,"category_coverage":load("category_coverage.json"),"tables":tables}


def write_project(project, name, database, report_pages):
    validate_model(database,report_pages)
    report_folder=project/f"{name}.Report"
    model_folder=project/f"{name}.SemanticModel"
    report_def=report_folder/"definition"
    metadata="https://developer.microsoft.com/json-schemas/fabric"
    json_file(project/f"{name}.pbip",{
        "$schema":f"{metadata}/pbip/pbipProperties/1.0.0/schema.json",
        "version":"1.0","artifacts":[{"report":{"path":report_folder.name}}],
        "settings":{"enableAutoRecovery":True},
    })
    json_file(model_folder/"definition.pbism",{
        "$schema":f"{metadata}/item/semanticModel/definitionProperties/1.0.0/schema.json", "version":"4.0","settings":{},
    })
    json_file(model_folder/"model.bim",database)
    json_file(model_folder/"diagramLayout.json",model_diagram())
    json_file(report_folder/"definition.pbir",{
        "$schema":f"{metadata}/item/report/definitionProperties/2.0.0/schema.json","version":"4.0",
        "datasetReference":{"byPath":{"path":f"../{model_folder.name}"}},
    })
    json_file(report_def/"version.json",{"$schema":f"{ROOT_SCHEMA}/versionMetadata/1.0.0/schema.json","version":"2.0.0"})
    theme="Commerce.json"
    versions={"visual":"1.8.78","report":"2.0.78","page":"1.3.78"}
    json_file(report_def/"report.json",{
        "$schema":f"{ROOT_SCHEMA}/report/3.0.0/schema.json",
        "themeCollection":{"customTheme":{"name":theme,"reportVersionAtImport":versions,"type":"RegisteredResources"}},
        "resourcePackages":[{"name":"RegisteredResources","type":"RegisteredResources",
                             "items":[{"name":theme,"path":theme,"type":"CustomTheme"}]}],
    })
    json_file(report_folder/"StaticResources"/"RegisteredResources"/theme,{
        "name":"Commerce 2.0","dataColors":[BLUE,TEAL,ORANGE,"#637FAC","#9170A1","#296065"],
        "foreground":TEXT,"background":PAPER,"tableAccent":BLUE,
        "textClasses":{"title":{"fontFace":"Segoe UI","color":NAVY},"label":{"fontFace":"Segoe UI","color":TEXT}},
    })
    json_file(report_def/"pages"/"pages.json",{
        "$schema":f"{ROOT_SCHEMA}/pagesMetadata/1.0.0/schema.json",
        "pageOrder":[page.key for page in report_pages],"activePageName":report_pages[0].key,
    })
    for page in report_pages:
        folder=report_def/"pages"/page.key
        json_file(folder/"page.json",page.definition())
        for visual in page.items.values():
            json_file(folder/"visuals"/visual["name"]/"visual.json",visual)


def build():
    bundle=OUTPUT/"import"/"accepted_aggregates.json"
    json_file(bundle,verify_exports())
    report_pages=pages()
    database=model(bundle)
    project=OUTPUT/"desktop"
    write_project(project, NAME, database, report_pages)
    formulas=OUTPUT/"MEASURES.dax"
    formulas.write_text(
        "\n\n".join(f"// {m['displayFolder']} · {m['formatString'] or '文本'}\n{m['name']} =\n{m['expression']}" for m in measures())
        +"\n",encoding="utf-8",
    )
    (OUTPUT/"VALIDATION.dax").write_text(build_checks(EXPORT),encoding="utf-8")
    print(f"Generated {len(report_pages)} pages, {sum(len(p.items) for p in report_pages)} visuals, "
          f"{len(database['model']['tables'])} model tables, {len(measures())} explicit measures.\n"
          f"{project/ (NAME + '.pbip')}")


if __name__=="__main__":
    build()
