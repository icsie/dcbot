"""Build a source-only release archive without private configuration."""
from pathlib import Path
import tarfile

ROOT = Path(__file__).resolve().parent


def package(destination):
  names = ["Dockerfile",".dockerignore","requirements.txt","compose.yaml"]
  paths = [ROOT/name for name in names]+sorted((ROOT/"dcbot").glob("*.py"))
  with tarfile.open(destination,"w:gz") as archive:
    for path in paths:
      if not path.is_file() or path.is_symlink() or not path.resolve().is_relative_to(ROOT):
        raise ValueError(path.name)
      archive.add(path,arcname=path.relative_to(ROOT).as_posix(),recursive=False)


if __name__=="__main__":
  out = ROOT/"dcbot-1.5.0.tar.gz"
  package(out)
  print(out)
