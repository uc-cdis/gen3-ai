"""Tests that the generated OpenAPI spec stays fit for a public, user-facing audience."""

from fastapi import FastAPI

from common.fastapi.testing import OpenApiDocsContract
from gen3_ai_model_repo.main import get_app as get_service_app


class TestOpenApiDocs(OpenApiDocsContract):
    """Applies the shared OpenAPI docs contract to this service."""

    expects_public_operations = True
    authenticated_path_prefixes = ("/api",)

    @staticmethod
    def get_app() -> FastAPI:
        """
        Return this service's app.

        Returns:
            FastAPI: The gen3_ai_model_repo app.
        """
        return get_service_app()

    def test_model_operations_have_one_models_tag(self) -> None:
        """Every visible Model Repo operation is grouped under Models once."""
        document = self.get_app().openapi()
        model_operations = {
            (path, method): operation
            for path, item in document["paths"].items()
            for method, operation in item.items()
            if method in {"get", "head", "post", "put", "patch", "delete"}
            and (path.startswith("/api/models/") or path == "/api/repos/create" or "/resolve/" in path)
        }

        assert model_operations
        assert all(operation.get("tags") == ["Models"] for operation in model_operations.values())

    def test_tree_operations_do_not_advertise_expand(self) -> None:
        """The HF tree endpoints expose only supported query parameters."""
        document = self.get_app().openapi()
        tree_operations = [
            item["get"]
            for path, item in document["paths"].items()
            if path.startswith("/api/models/") and "/tree/" in path
        ]

        assert len(tree_operations) == 2
        for operation in tree_operations:
            assert "expand" not in {parameter["name"] for parameter in operation.get("parameters", [])}
