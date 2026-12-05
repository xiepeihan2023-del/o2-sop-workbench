"""Read a review ZIP and keep its task file and referenced materials."""

from io import BytesIO
from pathlib import Path, PurePosixPath
import os
import shutil
from tempfile import TemporaryDirectory
from zipfile import BadZipFile, ZipFile

from contracts import MAX_FILE_BYTES, input_errors, safe_relative
from engine import inside, rows

UPLOAD_LIMIT = 128 * 1024 * 1024


def valid_name(name):
    return safe_relative(name) and not any(
        segment.endswith((" ", ".")) or getattr(os.path, "isreserved", lambda _: False)(segment)
        for segment in name.split("/")
    )


def unpack_review(payload, destination):
    try:
        with ZipFile(BytesIO(payload)) as archive:
            files = {}
            folded = set()
            for member in archive.infolist():
                name = member.filename.rstrip("/")
                if not valid_name(name):
                    raise ValueError("压缩包内含无效路径，请从原始审核资料重新压缩。")
                if member.is_dir():
                    continue
                if name.casefold() in folded:
                    raise ValueError("压缩包内有重名文件，请检查后重新导入。")
                folded.add(name.casefold())
                files[name] = member
            candidates = [name for name in files if PurePosixPath(name).suffix.lower() == ".jsonl"]
            for preferred in ("audit_inputs.jsonl", "tasks.jsonl"):
                matches = [name for name in candidates if PurePosixPath(name).name.lower() == preferred]
                if matches:
                    candidates = matches
                    break
            if len(candidates) != 1:
                raise ValueError("请在资料包中放入一份审核任务清单（audit_inputs.jsonl），并附齐对应材料。")
            manifest = files[candidates[0]]
            if manifest.file_size > MAX_FILE_BYTES:
                raise ValueError("审核任务清单过大，请分成多个批次。")
            prefix = PurePosixPath(manifest.filename).parent
            destination.parent.mkdir(parents=True, exist_ok=True)
            with TemporaryDirectory(dir=destination.parent) as temporary:
                root = Path(temporary)
                tasks_path = root / "audit_inputs.jsonl"
                tasks_path.write_bytes(archive.read(manifest))
                tasks = rows(tasks_path)
                if not tasks:
                    raise ValueError("审核任务清单是空的，请换一份有审核记录的资料包。")
                ids = set()
                required = {}
                for i, task in enumerate(tasks, 1):
                    if input_errors(task):
                        raise ValueError(f"审核任务清单第 {i} 条缺少必填信息或格式有误，请检查申报和材料。")
                    if task["audit_unit_id"] in ids:
                        raise ValueError(f"审核任务清单第 {i} 条的审核编号重复。")
                    ids.add(task["audit_unit_id"])
                    for material in task["materials"]:
                        name = material["relative_path"]
                        member = files.get((prefix / name).as_posix())
                        if not member or not valid_name(name) or name.casefold() == tasks_path.name:
                            raise ValueError(f"第 {i} 条审核任务缺少材料 {PurePosixPath(name).name}。")
                        required[name] = member
                if manifest.file_size + sum(m.file_size for m in required.values()) > UPLOAD_LIMIT:
                    raise ValueError("资料展开后过大，请分成多个批次。")
                for name, member in required.items():
                    path = inside(root, name)
                    path.parent.mkdir(parents=True, exist_ok=True)
                    with archive.open(member) as source, path.open("xb") as target:
                        shutil.copyfileobj(source, target)
                # The temporary directory and output are siblings in the workbench state.
                root.rename(destination)
                return destination / tasks_path.name, len(tasks)
    except (BadZipFile, RuntimeError, NotImplementedError) as err:
        raise ValueError("读不出该 ZIP。请选择一个可正常解压且没有密码的审核资料包。") from err
