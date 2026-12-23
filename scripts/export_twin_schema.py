"""Emit the versioned Pydantic JSON Schema to stdout."""
import json
from app.domain.contracts import WarehouseAnalysisResult

if __name__ == '__main__':
    print(json.dumps(WarehouseAnalysisResult.model_json_schema(by_alias=True), indent=2))
