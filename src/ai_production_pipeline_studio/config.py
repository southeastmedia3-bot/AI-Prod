from __future__ import annotations

import ipaddress
import json
import logging
import os
from pathlib import Path
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from ai_production_pipeline_studio.secure_store import protect_text, unprotect_text

logger = logging.getLogger(__name__)
_PROTECTED = "dpapi:"


def default_data_dir() -> Path:
    local_app_data = os.environ.get("LOCALAPPDATA")
    if local_app_data:
        return Path(local_app_data) / "AIProductionPipelineStudio"
    return Path.home() / ".ai-production-pipeline-studio"


class AppSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    data_dir: Path = Field(default_factory=default_data_dir)
    project_roots: list[Path] = Field(default_factory=list)
    blender_executable: Path | None = None
    ffmpeg_executable: Path | None = None
    ffprobe_executable: Path | None = None
    default_video_frame_rate: float = Field(default=24.0, gt=0, le=240)
    comfyui_base_url: str = "http://127.0.0.1:8188"
    comfyui_installation_dir: Path | None = None
    comfyui_startup_executable: Path | None = None
    comfyui_startup_args: list[str] = Field(default_factory=list)
    comfyui_startup_timeout_seconds: float = Field(default=120.0, gt=0, le=900)
    comfyui_workflow_file: Path | None = None
    comfyui_image_workflow_file: Path | None = None
    comfyui_video_workflow_file: Path | None = None
    comfyui_positive_prompt_node_id: str | None = None
    comfyui_positive_prompt_input: str | None = None
    comfyui_negative_prompt_node_id: str | None = None
    comfyui_negative_prompt_input: str | None = None
    comfyui_execution_timeout_seconds: float = Field(default=1800.0, gt=0, le=86400)
    comfyui_poll_interval_seconds: float = Field(default=1.0, gt=0, le=30)
    # A render starts only once the GPU has cooled to the first temperature and is
    # stopped at the second. The cooling wait ends after the timeout.
    gpu_resume_temperature_c: int = Field(default=65, ge=30, le=100)
    gpu_stop_temperature_c: int = Field(default=84, ge=50, le=100)
    gpu_cooldown_timeout_seconds: float = Field(default=600.0, ge=0, le=3600)
    qwen_base_url: str = "http://127.0.0.1:1234/v1"
    qwen_model: str = Field(default="qwen2.5", min_length=1, max_length=200)
    qwen_timeout_seconds: float = Field(default=120.0, gt=0, le=600)
    qwen_api_key: str = ""
    # Let the planning model reason before answering: several times slower on the GPU.
    qwen_reasoning: bool = False
    blender_task_timeout_seconds: float = Field(default=180.0, gt=0, le=86400)
    blender_campaign_timeout_seconds: float = Field(default=86400.0, gt=0, le=86400)
    task_retry_limit: int = Field(default=3, ge=0, le=10)
    task_retry_base_delay_seconds: float = Field(default=5.0, gt=0, le=3600)
    connection_timeout_seconds: float = Field(default=3.0, gt=0, le=60)
    local_api_port: int = Field(default=8765, ge=1, le=65535)

    @field_validator("data_dir", mode="before")
    @classmethod
    def expand_data_dir(cls, value: object) -> object:
        if isinstance(value, (str, Path)):
            return Path(value).expanduser()
        return value

    @field_validator("blender_executable", mode="before")
    @classmethod
    def expand_blender_path(cls, value: object) -> object:
        if isinstance(value, (str, Path)) and str(value).strip():
            return Path(value).expanduser()
        return None if value == "" else value

    @field_validator("project_roots", mode="before")
    @classmethod
    def expand_project_roots(cls, value: object) -> object:
        if isinstance(value, list):
            return [Path(path).expanduser() for path in value]
        return value

    @field_validator(
        "comfyui_installation_dir",
        "comfyui_startup_executable",
        "comfyui_workflow_file",
        "comfyui_image_workflow_file",
        "comfyui_video_workflow_file",
        "ffmpeg_executable",
        "ffprobe_executable",
        mode="before",
    )
    @classmethod
    def expand_media_paths(cls, value: object) -> object:
        if isinstance(value, (str, Path)) and str(value).strip():
            return Path(value).expanduser()
        return None if value == "" else value

    @field_validator("comfyui_base_url")
    @classmethod
    def require_loopback_comfyui_url(cls, value: str) -> str:
        parsed = urlsplit(value)
        if parsed.scheme != "http" or not parsed.hostname:
            raise ValueError("ComfyUI must use an http URL on a loopback host")
        try:
            port = parsed.port
        except ValueError as exc:
            raise ValueError("ComfyUI URL contains an invalid port") from exc
        if port is not None and not 1 <= port <= 65535:
            raise ValueError("ComfyUI port must be between 1 and 65535")
        if parsed.username or parsed.password or parsed.query or parsed.fragment:
            raise ValueError("ComfyUI URL must not contain credentials, query, or fragment")
        hostname = parsed.hostname.lower()
        if hostname != "localhost":
            try:
                address = ipaddress.ip_address(hostname)
            except ValueError as exc:
                raise ValueError("ComfyUI must bind to localhost or a loopback IP") from exc
            if not address.is_loopback:
                raise ValueError("ComfyUI must bind to localhost or a loopback IP")
        return value.rstrip("/")

    @field_validator("qwen_base_url")
    @classmethod
    def require_loopback_qwen_url(cls, value: str) -> str:
        parsed = urlsplit(value)
        if parsed.scheme != "http" or not parsed.hostname:
            raise ValueError("Qwen must use an http URL on a loopback host")
        try:
            port = parsed.port
        except ValueError as exc:
            raise ValueError("Qwen URL contains an invalid port") from exc
        if port is not None and not 1 <= port <= 65535:
            raise ValueError("Qwen port must be between 1 and 65535")
        if parsed.username or parsed.password or parsed.query or parsed.fragment:
            raise ValueError("Qwen URL must not contain credentials, query, or fragment")
        hostname = parsed.hostname.lower()
        if hostname != "localhost":
            try:
                address = ipaddress.ip_address(hostname)
            except ValueError as exc:
                raise ValueError("Qwen must bind to localhost or a loopback IP") from exc
            if not address.is_loopback:
                raise ValueError("Qwen must bind to localhost or a loopback IP")
        return value.rstrip("/")

    @field_validator("qwen_model")
    @classmethod
    def normalize_qwen_model(cls, value: str) -> str:
        model = value.strip()
        if not model:
            raise ValueError("Qwen model name must not be empty")
        return model

    @model_validator(mode="after")
    def validate_comfyui_startup_paths(self) -> AppSettings:
        if self.comfyui_startup_executable and not self.comfyui_startup_executable.is_absolute():
            raise ValueError("ComfyUI startup executable must be an absolute path")
        if self.comfyui_installation_dir and not self.comfyui_installation_dir.is_absolute():
            raise ValueError("ComfyUI installation directory must be an absolute path")
        if self.comfyui_workflow_file and not self.comfyui_workflow_file.is_absolute():
            raise ValueError("ComfyUI workflow file must be an absolute path")
        if self.comfyui_image_workflow_file and not self.comfyui_image_workflow_file.is_absolute():
            raise ValueError("ComfyUI image workflow file must be an absolute path")
        if self.comfyui_video_workflow_file and not self.comfyui_video_workflow_file.is_absolute():
            raise ValueError("ComfyUI video workflow file must be an absolute path")
        if self.ffmpeg_executable and not self.ffmpeg_executable.is_absolute():
            raise ValueError("FFmpeg executable must be an absolute path")
        if self.ffprobe_executable and not self.ffprobe_executable.is_absolute():
            raise ValueError("FFprobe executable must be an absolute path")
        if any(len(argument) > 2000 for argument in self.comfyui_startup_args):
            raise ValueError("ComfyUI startup arguments must be 2000 characters or fewer")
        prompt_mappings = (
            (
                "positive prompt",
                self.comfyui_positive_prompt_node_id,
                self.comfyui_positive_prompt_input,
            ),
            (
                "negative prompt",
                self.comfyui_negative_prompt_node_id,
                self.comfyui_negative_prompt_input,
            ),
        )
        for label, node_id, input_name in prompt_mappings:
            if bool(node_id) != bool(input_name):
                raise ValueError(f"ComfyUI {label} node ID and input name must be set together")
        if self.comfyui_workflow_file and not all(
            (self.comfyui_positive_prompt_node_id, self.comfyui_positive_prompt_input)
        ):
            raise ValueError(
                "A legacy ComfyUI workflow requires an explicit positive-prompt mapping"
            )
        return self


def settings_path() -> Path:
    return default_data_dir() / "settings.json"


def load_settings(path: Path | None = None) -> AppSettings:
    config_path = path or settings_path()
    if not config_path.exists():
        return AppSettings()
    with config_path.open("r", encoding="utf-8") as config_file:
        data = json.load(config_file)
    if isinstance(data, dict) and str(data.get("qwen_api_key", "")).startswith(_PROTECTED):
        try:
            data["qwen_api_key"] = unprotect_text(data["qwen_api_key"].removeprefix(_PROTECTED))
        except (OSError, ValueError) as exc:
            # Typical after copying the file to another account or computer.
            logger.warning("The saved Qwen API key cannot be decrypted; enter it again: %s", exc)
            data["qwen_api_key"] = ""
    return AppSettings.model_validate(data)


def save_settings(settings: AppSettings, path: Path | None = None) -> Path:
    config_path = path or settings_path()
    config_path.parent.mkdir(parents=True, exist_ok=True)
    payload = settings.model_dump(mode="json")
    payload["qwen_api_key"] = _protected(settings.qwen_api_key)
    _write_json(config_path, payload)
    return config_path


def protect_stored_api_key(path: Path | None = None) -> bool:
    """Encrypt a key still saved as plain text, leaving every other setting as written."""
    config_path = path or settings_path()
    if os.name != "nt" or not config_path.exists():
        return False
    data = json.loads(config_path.read_text(encoding="utf-8"))
    key = data.get("qwen_api_key") if isinstance(data, dict) else None
    if not isinstance(key, str) or not key or key.startswith(_PROTECTED):
        return False
    data["qwen_api_key"] = _protected(key)
    _write_json(config_path, data)
    return True


def _protected(key: str) -> str:
    # DPAPI exists only on Windows; elsewhere the key is stored as entered.
    return _PROTECTED + protect_text(key) if key and os.name == "nt" else key


def _write_json(path: Path, payload: object) -> None:
    temporary_path = path.with_suffix(path.suffix + ".tmp")
    temporary_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    temporary_path.replace(path)
