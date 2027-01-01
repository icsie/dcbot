"""按需讀取專案 .env，不修改程序環境或搜尋上層目錄。"""

from functools import cache
import os
from pathlib import Path

from dotenv import dotenv_values


ROOT = Path(__file__).resolve().parents[1]
ENV_FILE = ROOT / ".env"


@cache
def local_values(path):
  return dotenv_values(path, encoding="utf-8-sig", interpolate=False)


def setting(name, default=""):
  if name in os.environ:
    return os.environ[name].strip()
  return (local_values(ENV_FILE).get(name) or "").strip() or default


def same_endpoint(default_url):
  url = (local_values(ENV_FILE).get("LLM_BASE_URL") or "").strip() or default_url
  return setting("LLM_BASE_URL", default_url).rstrip("/") == url.rstrip("/")


def llm_ca(default_url):
  legacy = ROOT / "llmapi-ca.crt"
  override = os.environ.get("LLM_CA_FILE", "").strip()
  if override:
    path = ROOT / override
    if path != legacy or path.exists() or not same_endpoint(default_url):
      return path, "環境變數"
  configured = (local_values(ENV_FILE).get("LLM_CA_FILE") or "").strip()
  if configured:
    return ROOT / configured, ".env（舊路徑不存在）" if override else ".env"
  return legacy, "預設路徑"


def llm_key(default_url):
  """只有相同服務端點才可改用檔案中的金鑰。"""
  def valid(value):
    return bool(value) and value.isascii() and value.isprintable() and " " not in value

  override = os.environ.get("LLM_API_KEY", "").strip()
  if valid(override):
    return override, "環境變數"
  values = local_values(ENV_FILE)
  key = (values.get("LLM_API_KEY") or "").strip()
  if valid(key):
    if not same_endpoint(default_url):
      return "", "LLM_BASE_URL 與 .env 端點不同，請為此端點設定環境變數 LLM_API_KEY"
    if "LLM_API_KEY" in os.environ:
      return key, ".env（已略過無效的環境變數）"
    return key, ".env"
  return "", "請在專案根目錄 .env 或環境變數設定有效的 LLM_API_KEY"
