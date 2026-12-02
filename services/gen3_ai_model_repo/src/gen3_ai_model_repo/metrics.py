"""Metrics helpers for the Gen3 AI model repo service."""

from common.metrics import ServiceMetrics


class AiModelRepoServiceMetrics(ServiceMetrics):
    """Service metrics collector for the Gen3 AI model repo service."""

    def add_models_count_metric(self, model_count: int, **labels) -> None:
        """
        Set a gauge for the current number of model repositories.

        Args:
            model_count (int): Model count used by this operation.
            **labels (Any): Labels used by this operation.
        """
        if not self.metrics_client.enabled:
            return
        self.metrics_client.set_gauge(
            name="gen3_ai_model_repo_models_count",
            description="Observed number of model repositories.",
            labels={"service": "gen3_ai_model_repo", **labels},
            value=model_count,
        )

    def add_stored_files_count_metric(self, file_count: int, **labels) -> None:
        """
        Set a gauge for the current number of tracked files.

        Args:
            file_count (int): File count used by this operation.
            **labels (Any): Labels used by this operation.
        """
        if not self.metrics_client.enabled:
            return
        self.metrics_client.set_gauge(
            name="gen3_ai_model_repo_files_count",
            description="Observed number of files tracked in model repositories.",
            labels={"service": "gen3_ai_model_repo", **labels},
            value=file_count,
        )

    def add_stored_models_size_metric(self, total_size_bytes: int, **labels) -> None:
        """
        Set a gauge for total stored model size in bytes.

        Args:
            total_size_bytes (int): Total size bytes used by this operation.
            **labels (Any): Labels used by this operation.
        """
        if not self.metrics_client.enabled:
            return
        self.metrics_client.set_gauge(
            name="gen3_ai_model_repo_total_size_bytes",
            description="Observed total size in bytes of model files stored by the service.",
            labels={"service": "gen3_ai_model_repo", **labels},
            value=total_size_bytes,
        )
