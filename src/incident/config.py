from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    llm_provider: str = "ollama"
    ollama_model: str = "qwen2.5:1.5b"
    ollama_base_url: str = "http://127.0.0.1:11434"
    temperature: float = 0.0
    num_ctx: int = 2048
    top_issues: int = 5  # error groups shown in the report
    explain_issues: int = 3  # error groups sent to the model
    max_prompt_chars: int = 1500  # D6: budget for the issue text sent to the model

    embed_model: str = "nomic-embed-text"
    chroma_host: str = "127.0.0.1"  # not "localhost": Windows tries IPv6 first, +2 s per connection
    chroma_port: int = 8002
    chroma_collection: str = "runbooks"
    runbooks_dir: str = "runbooks"
    reports_dir: str = "reports"
    max_distance: float = 0.33  # cosine distance; a runbook further away is ignored
    max_issue_chars_with_runbooks: int = 1200  # issue budget when runbook text is added
    max_runbook_chars: int = 1200  # budget for the runbook text sent to the model

    kube_context: str = ""  # must be set: kubectl's current context may be another cluster
    kube_namespace: str = "default"
    kube_as: str = ""  # read as this account, e.g. system:serviceaccount:shop:incident-reader
    kube_workloads: str = ""  # comma-separated `app` labels that `incident watch` reports on
    alertmanager_namespace: str = "monitoring"
    alertmanager_service: str = "kube-prometheus-stack-alertmanager:9093"
    watch_seconds: int = 30
