"""Almacenamiento seguro de la memoria de AGIX entre varias sesiones a la vez.

Cada sesión de Claude Code arranca su propio servidor, y todos escriben en la misma carpeta.
Antes, cada uno guardaba su copia en memoria y reescribía el archivo entero: el último en
escribir borraba lo que habían registrado los demás. Aquí:

- lock(): bloqueo entre procesos (y reentrante dentro del proceso) sobre .agix.lock.
- write_text() / write_json(): escritura atómica (temporal + os.replace), con reintentos porque
  en Windows el reemplazo falla mientras otro proceso (p. ej. un hook) tiene el archivo abierto.
- read_json(): si el archivo está corrupto (JSON roto o bytes que no son UTF-8) lo aparta como
  <nombre>.corrupto-<fecha> con sus bytes intactos y lo anota en problems y en el log (stderr);
  nunca se sobrescribe un archivo ilegible. Un UTF-8 válido con BOM (Bloc de notas) se lee bien.
  Se escribe siempre UTF-8 sin BOM.
- daily_backup(): copia diaria de los datos en backups/AAAA-MM-DD (se conservan 7; nunca se borra la última copia válida de una base omitida). Las bases
  SQLite se copian con la API de backup de sqlite3 (coherente aunque estén en uso) y cada copia
  se valida con PRAGMA quick_check.
- recover_sqlite(): al arrancar, una base SQLite dañada se aparta (con sus -wal/-shm/-journal, sin
  modificar los bytes) y se restaura la copia de seguridad más reciente que pase quick_check.

Sin dependencias fuera de la biblioteca estándar.
"""
from __future__ import annotations

import json
import logging
import os
import shutil
import sqlite3
import tempfile
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

log = logging.getLogger("agix-mcp.storage")  # a stderr: stdout es el canal del protocolo MCP y de los hooks

READ_ENCODING = "utf-8-sig"  # lee con y sin BOM; write_text escribe siempre "utf-8" (sin BOM)
LOCK_FILE = ".agix.lock"
LOCK_TIMEOUT = 15.0
BACKUP_DIR = "backups"
BACKUP_KEEP = 7

problems: list[str] = []  # avisos de esta ejecución (archivos apartados, copias fallidas...)

STARTUP_LOCK_TIMEOUT = 2.0  # espera máxima del arranque por el bloqueo; si no, se aplaza (server.py)

_rlock = threading.RLock()
_local = threading.local()


class StorageBusy(RuntimeError):
    pass


class PureToolStorageAccess(AssertionError):
    """Una herramienta marcada como "sin almacenamiento" (o "solo lectura de memoria en proceso")
    ha llamado a storage. Se ejecutan sin el bloqueo de la carpeta de datos, así que tocar el
    disco sería una condición de carrera con otras sesiones: es un error de programación."""


def _guard(operation: str) -> None:
    if getattr(_local, "forbid", 0):
        raise PureToolStorageAccess(
            f"storage.{operation}() llamado desde una herramienta que se ejecuta fuera del bloqueo "
            "de la carpeta de datos; si necesita el almacenamiento, hay que sacarla de "
            "TOOL_STORAGE en server.py")


@contextmanager
def forbid_storage():
    """Dentro del bloque (en este hilo) cualquier acceso a storage lanza PureToolStorageAccess."""
    _local.forbid = getattr(_local, "forbid", 0) + 1
    try:
        yield
    finally:
        _local.forbid -= 1


def _try_lock(fh) -> bool:
    try:
        if os.name == "nt":
            import msvcrt

            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError:
        return False


def _unlock(fh) -> None:
    try:
        if os.name == "nt":
            import msvcrt

            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
    except OSError:
        pass


@contextmanager
def lock(data_dir: Path, timeout: float | None = None):
    """Bloqueo exclusivo de una carpeta de datos entre procesos; reentrante por carpeta en el hilo.

    Cada carpeta tiene su propio bloqueo: tomar el de la memoria del proyecto y, dentro, el de
    la Qualia global bloquea las dos. Orden fijo para no provocar interbloqueos: proyecto y
    después Qualia, nunca al revés. timeout: LOCK_TIMEOUT si no se indica (se lee al llamar)."""
    _guard("lock")
    if timeout is None:
        timeout = LOCK_TIMEOUT
    with _rlock:
        held = getattr(_local, "held", None)
        if held is None:
            held = _local.held = {}
        key = os.path.normcase(str(Path(data_dir).resolve()))
        if held.get(key):
            held[key] += 1
            try:
                yield
            finally:
                held[key] -= 1
            return
        path = Path(data_dir) / LOCK_FILE
        fh = open(path, "a+b")
        try:
            deadline = time.monotonic() + timeout
            while not _try_lock(fh):
                if time.monotonic() > deadline:
                    raise StorageBusy("La memoria de AGIX está ocupada por otra sesión; reinténtalo")
                time.sleep(0.05)
            held[key] = 1
            try:
                yield
            finally:
                held[key] = 0
                _unlock(fh)
        finally:
            fh.close()


def write_text(path: Path, text: str, retries: int = 40) -> None:
    _guard("write_text")
    path = Path(path)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    tmp.write_text(text, encoding="utf-8")
    for attempt in range(retries):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:  # Windows: alguien tiene el archivo abierto ahora mismo
            if attempt == retries - 1:
                tmp.unlink(missing_ok=True)
                raise
            time.sleep(0.05)


def write_json(path: Path, data, indent: int | None = 2) -> None:
    _guard("write_json")
    write_text(path, json.dumps(data, ensure_ascii=False, indent=indent, default=str))


def report_problem(message: str) -> None:
    """Anota un aviso en problems (storage_problems de agix_memory_scope) y en el log (stderr).

    Una sola vez por mensaje: un mismo registro corrupto que se lee en cada llamada, o en cada
    arranque dentro del mismo proceso, no acumula avisos repetidos."""
    if message in problems:
        return
    problems.append(message)
    log.warning(message)


def quarantine(path: Path, why: str) -> Path | None:
    _guard("quarantine")
    path = Path(path)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
    target = path.with_name(f"{path.name}.corrupto-{stamp}")
    n = 1
    while target.exists():  # dos apartados en el mismo segundo no deben pisarse
        n += 1
        target = path.with_name(f"{path.name}.corrupto-{stamp}-{n}")
    try:
        os.replace(path, target)  # se mueve, no se reescribe: los bytes quedan intactos
    except OSError as exc:
        aviso = f"{path.name} está corrupto ({why}) y no se pudo apartar: {exc}"
        problems.append(aviso)
        log.warning(aviso)
        return None
    aviso = (f"{path.name} estaba corrupto ({why}). Se apartó sin modificarlo: la copia apartada "
             f"es el original, con sus bytes intactos, y está en {target}. Alternativa: restaurar "
             f"una copia anterior desde {path.parent / BACKUP_DIR}{os.sep}.")
    problems.append(aviso)
    log.warning(aviso)
    return target


def read_json(path: Path, default=None):
    """Lee un JSON; si no existe devuelve default; si está corrupto (JSON roto o bytes que no son
    UTF-8) lo aparta y devuelve default. UTF-8 con BOM es válido."""
    _guard("read_json")
    path = Path(path)
    if not path.exists():
        return default
    for attempt in range(20):
        try:
            raw = path.read_bytes()
            break
        except PermissionError:  # Windows: se está reemplazando en este instante
            time.sleep(0.05)
    else:
        raise StorageBusy(f"No se pudo leer {path.name}")
    try:
        text = raw.decode(READ_ENCODING)
    except UnicodeDecodeError as exc:
        # el motivo, sin el contenido: solo el tipo de fallo y la posición
        quarantine(path, f"no es UTF-8 válido: {exc.reason} en el byte {exc.start}")
        return default
    try:
        return json.loads(text)
    except ValueError as exc:
        quarantine(path, str(exc).split(":")[0])
        return default


def mtime(path: Path) -> float | None:
    _guard("mtime")
    try:
        return Path(path).stat().st_mtime_ns
    except OSError:
        return None


SQLITE_AUX = ("-wal", "-shm", "-journal")  # ficheros auxiliares que SQLite deja junto a la base


def _is_sqlite_aux(p: Path) -> bool:
    return any(p.name.endswith(".db" + suffix) for suffix in SQLITE_AUX)


def _open_readable(path: Path, timeout: float):
    """Abre la base para leerla. Devuelve (conexión, carpeta temporal | None).

    En solo lectura SQLite no puede recuperar un -journal/-wal pendiente (daría "attempt to write a
    readonly database"), así que si la base tiene ficheros auxiliares se trabaja sobre una copia en
    una carpeta temporal, donde sí puede, sin tocar nunca los originales."""
    path = Path(path)
    aux = [Path(str(path) + s) for s in SQLITE_AUX if Path(str(path) + s).exists()]
    if not aux:
        return sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True, timeout=timeout), None
    scratch = Path(tempfile.mkdtemp(prefix="agix-check-"))
    try:
        for f in (path, *aux):
            shutil.copy2(f, scratch / f.name)
        return sqlite3.connect(str(scratch / path.name), timeout=timeout), scratch
    except BaseException:
        shutil.rmtree(scratch, ignore_errors=True)
        raise


def sqlite_problem(path: Path, timeout: float = 5.0) -> str | None:
    """None si la base SQLite está bien (o no existe); si no, el motivo del daño.

    Usa PRAGMA quick_check (con una copia de trabajo si hay -journal/-wal: ver _open_readable). Si
    no se puede comprobar porque está bloqueada u ocupada, lanza StorageBusy: eso NO es un daño y
    no debe llevar a apartarla."""
    _guard("sqlite_problem")
    path = Path(path)
    if not path.exists():
        return None
    scratch = None
    try:
        con, scratch = _open_readable(path, timeout)
        try:
            rows = con.execute("PRAGMA quick_check").fetchall()
        finally:
            con.close()
    except OSError as exc:
        raise StorageBusy(f"no se pudo comprobar {path.name}: {exc.strerror or type(exc).__name__}") from exc
    except sqlite3.OperationalError as exc:
        raise StorageBusy(f"no se pudo comprobar {path.name}: {exc}") from exc
    except sqlite3.DatabaseError as exc:
        return f"no es una base de datos válida ({exc})"
    finally:
        if scratch is not None:
            shutil.rmtree(scratch, ignore_errors=True)
    if rows == [("ok",)]:
        return None
    first = " ".join(str(rows[0][0]).split())[:80] if rows else "sin resultado"
    return f"quick_check detectó daños ({first}; {len(rows)} avisos)"


def _backup_sqlite(src_path: Path, dst_path: Path) -> None:
    """Copia coherente con la API de backup de sqlite3 (válida aunque la base esté en uso). La copia
    queda en un único fichero: se pasa a journal_mode=DELETE para que no necesite -wal/-shm."""
    src, scratch = _open_readable(Path(src_path), 5.0)
    dst = sqlite3.connect(str(dst_path))
    try:
        src.backup(dst)
        dst.execute("PRAGMA journal_mode=DELETE")
    finally:
        src.close()
        dst.close()
        if scratch is not None:
            shutil.rmtree(scratch, ignore_errors=True)


@dataclass
class SqliteRecovery:
    """Resultado de comprobar la base al arrancar.

    status: "ok" (sin cambios), "recuperada" (apartada y restaurada de una copia), "vacia" (apartada
    y sin copia válida: empieza vacía), "bloqueada" (dañada pero no se pudo apartar: no se ha
    tocado nada) o "sin_comprobar" (ocupada: no se pudo verificar, se usa tal cual)."""
    status: str
    reason: str = ""
    quarantined: Path | None = None
    restored_from: str | None = None


def _quarantine_sqlite(path: Path) -> Path:
    """Mueve la base y sus -wal/-shm/-journal a <nombre>.corrupto-<fecha>[-n][<sufijo>], con el mismo
    nombre único para todos y sin modificar sus bytes. Si algo falla, deshace lo movido y lanza."""
    path = Path(path)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")

    def taken(target: Path) -> bool:
        return target.exists() or any(Path(str(target) + s).exists() for s in SQLITE_AUX)

    target = path.with_name(f"{path.name}.corrupto-{stamp}")
    n = 1
    while taken(target):
        n += 1
        target = path.with_name(f"{path.name}.corrupto-{stamp}-{n}")
    moved: list[tuple[Path, Path]] = []
    try:
        os.replace(path, target)
        moved.append((path, target))
        for suffix in SQLITE_AUX:
            aux = Path(str(path) + suffix)
            if aux.exists():
                dest = Path(str(target) + suffix)
                os.replace(aux, dest)
                moved.append((aux, dest))
    except OSError:
        for src, dst in reversed(moved):  # no dejar la base a medias
            try:
                os.replace(dst, src)
            except OSError:
                pass
        raise
    return target


def _restore_latest_backup(path: Path) -> str | None:
    """Restaura la copia más reciente que pase quick_check; devuelve su fecha o None."""
    path = Path(path)
    root = path.parent / BACKUP_DIR
    if not root.is_dir():
        return None
    days = sorted((d for d in root.iterdir() if d.is_dir() and not d.name.endswith(".parcial")),
                  key=lambda d: d.name, reverse=True)
    for day in days:
        copy = day / path.name
        if not copy.is_file():
            continue
        tmp = path.with_name(path.name + ".restaurando.tmp")
        try:
            if sqlite_problem(copy) is not None:
                continue
            tmp.unlink(missing_ok=True)
            _backup_sqlite(copy, tmp)
            if sqlite_problem(tmp) is not None:
                tmp.unlink(missing_ok=True)
                continue
            os.replace(tmp, path)
        except (sqlite3.Error, OSError, StorageBusy):
            tmp.unlink(missing_ok=True)
            continue
        return day.name
    return None


def recover_sqlite(path: Path) -> SqliteRecovery:
    """Comprueba una base SQLite al arrancar; si está dañada la aparta y restaura la última copia
    válida (o empieza vacía). Si no se puede mover (p. ej. otro proceso la tiene abierta en Windows)
    no borra ni sobrescribe nada: devuelve "bloqueada". Siempre avisa en problems y en el log."""
    _guard("recover_sqlite")
    path = Path(path)
    try:
        reason = sqlite_problem(path)
    except StorageBusy as exc:
        report_problem(f"{path.name}: no se pudo comprobar su integridad ({exc}); se usa tal cual.")
        return SqliteRecovery("sin_comprobar", str(exc))
    if reason is None:
        return SqliteRecovery("ok")
    try:
        target = _quarantine_sqlite(path)
    except OSError as exc:
        why = exc.strerror or type(exc).__name__
        text = (f"{path.name} está dañada ({reason}) y no se pudo apartar ({why}); no se ha borrado ni "
                "modificado nada. Cierra los procesos que la usen y reinicia el servidor")
        report_problem(text + ". Las herramientas que dependen de ella quedan desactivadas.")
        return SqliteRecovery("bloqueada", text + ".")
    apartada = (f"Se apartó sin modificarlo, con sus -wal/-shm si los había y sus bytes intactos: "
                f"{target}.")
    restored = _restore_latest_backup(path)
    if restored:
        report_problem(f"{path.name} estaba dañada ({reason}). {apartada} Se restauró la copia de "
                       f"seguridad del {restored}; los datos posteriores a esa fecha solo están en "
                       "la copia apartada.")
        return SqliteRecovery("recuperada", reason, target, restored)
    report_problem(f"{path.name} estaba dañada ({reason}). {apartada} No había ninguna copia de "
                   "seguridad válida: se empieza con una base vacía y todos los datos anteriores solo "
                   "están en la copia apartada.")
    return SqliteRecovery("vacia", reason, target)


def daily_backup(data_dir: Path, keep: int = BACKUP_KEEP) -> Path | None:
    """Copia los datos en backups/AAAA-MM-DD si aún no hay copia de hoy; conserva `keep` días.

    Las bases SQLite se copian con la API de backup (los -wal/-shm/-journal no se copian aparte: la
    copia ya es coherente) y se comprueban con quick_check antes y después: una base dañada, o una
    copia que no pasa la comprobación, se omite con un aviso sin abortar el resto de la copia."""
    _guard("daily_backup")
    data_dir = Path(data_dir)
    root = data_dir / BACKUP_DIR
    today = root / datetime.now(timezone.utc).strftime("%Y-%m-%d")
    if today.exists():
        return None
    files = [p for p in data_dir.iterdir() if p.is_file() and p.name != LOCK_FILE
             and not p.name.endswith(".tmp") and ".corrupto-" not in p.name and not _is_sqlite_aux(p)]

    def valid(p: Path) -> bool:  # una copia de un JSON roto no sirve: se queda fuera
        if p.suffix != ".json":
            return True
        try:
            json.loads(p.read_text(encoding=READ_ENCODING))
            return True
        except (OSError, ValueError):
            return False

    files = [p for p in files if valid(p)]
    if not files:
        return None
    partial = today.with_name(today.name + ".parcial")
    shutil.rmtree(partial, ignore_errors=True)
    partial.mkdir(parents=True)
    try:
        for p in files:
            if p.suffix == ".db":
                dst = partial / p.name
                try:
                    problem = sqlite_problem(p)
                    if problem is not None:
                        report_problem(f"No se copió {p.name} a la copia diaria: está dañada ({problem}).")
                        continue
                    _backup_sqlite(p, dst)
                    problem = sqlite_problem(dst)
                except (sqlite3.Error, StorageBusy, OSError) as exc:
                    dst.unlink(missing_ok=True)
                    report_problem(f"No se copió {p.name} a la copia diaria: {exc}.")
                    continue
                if problem is not None:
                    dst.unlink(missing_ok=True)
                    report_problem(f"La copia diaria de {p.name} no pasó quick_check ({problem}); "
                                   "se descarta.")
            else:
                shutil.copy2(p, partial / p.name)
        if not any(partial.iterdir()):
            shutil.rmtree(partial, ignore_errors=True)
            return None
        os.replace(partial, today)
    except Exception as exc:
        problems.append(f"No se pudo hacer la copia de seguridad diaria: {exc}")
        shutil.rmtree(partial, ignore_errors=True)
        return None
    days = sorted(d for d in root.iterdir() if d.is_dir() and not d.name.endswith(".parcial"))
    doomed = days[:-keep] if keep > 0 else []
    protected = _last_valid_copies(files, days, today, keep)
    for old in doomed:
        if old.name in protected:
            continue
        shutil.rmtree(old, ignore_errors=True)
    return today


def _last_valid_copies(files: list[Path], days: list[Path], today: Path, keep: int) -> set[str]:
    """Nombres de las carpetas de copia que la rotación NO debe borrar: para cada base SQLite que hoy
    se omitió (dañada o bloqueada), la carpeta más reciente que contenga una versión que pase
    quick_check, aunque supere `keep`. Avisa en problems. Cuando la base vuelve a copiarse bien, esa
    carpeta deja de ser la última válida y rota con normalidad."""
    protected: set[str] = set()
    window = {d.name for d in (days[-keep:] if keep > 0 else [])}
    for p in files:
        if p.suffix != ".db" or (today / p.name).exists():
            continue
        for day in reversed(days):
            copy = day / p.name
            if day == today or not copy.is_file():
                continue
            try:
                if sqlite_problem(copy) is not None:
                    continue
            except (sqlite3.Error, StorageBusy, OSError):
                continue
            if day.name not in window:  # solo es noticia si la rotación la habría borrado
                protected.add(day.name)
                report_problem(f"Se conserva la copia del {day.name} porque es la última válida de "
                               f"{p.name}.")
            break
    return protected
