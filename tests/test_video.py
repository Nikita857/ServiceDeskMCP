"""
Расшифровка видео.

Сама модель распознавания не запускается: тесты подменяют transcribe() и проверяют то,
что ломается на самом деле — жизненный цикл фоновой задачи, атомарность записи, границы
папок и тексты, по которым модель принимает решения.
"""
import os
import threading
import time

import pytest

from servicedesk_mcp import config
from servicedesk_mcp.video import files, jobs
from servicedesk_mcp.video import tools as video_tools
from servicedesk_mcp.video.transcribe import _hhmmss

TRANSCRIPT = "Расшифровка видео: урок.mp4\n\n[00:00:01] Открой настройки принтера.\n"


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    """Свои папки видео и инструкций, чтобы тесты не трогали боевые каталоги."""
    videos = tmp_path / "videos"
    instructions = tmp_path / "instructions"
    videos.mkdir()
    instructions.mkdir()

    for module in (config, files):
        monkeypatch.setattr(module, "VIDEO_DIR", str(videos), raising=False)
        monkeypatch.setattr(module, "BASE_DIR", str(instructions), raising=False)

    jobs._reset()
    yield {"videos": videos, "instructions": instructions}
    jobs._reset()


def add_video(workspace, name="урок.mp4"):
    path = workspace["videos"] / name
    path.write_bytes(b"not-a-real-video")
    return path


def wait_until(predicate, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return False


# --- время ------------------------------------------------------------------------------

@pytest.mark.parametrize("seconds, expected", [
    (0, "00:00:00"), (61, "00:01:01"), (3661, "01:01:01"), (-5, "00:00:00"), (59.9, "00:00:59"),
])
def test_hhmmss(seconds, expected):
    assert _hhmmss(seconds) == expected


# --- границы папок ----------------------------------------------------------------------

def test_missing_video_lists_available(workspace):
    add_video(workspace, "инструкция.mp4")
    result = video_tools.transcribe_video("нет-такого.mp4")
    assert "не найдено" in result
    assert "инструкция.mp4" in result


def test_path_traversal_is_rejected(workspace):
    result = video_tools.transcribe_video("../../etc/passwd")
    assert "не найдено" in result or "Некорректное имя" in result


def test_non_video_extension_is_rejected(workspace):
    (workspace["videos"] / "заметка.txt").write_text("текст", encoding="utf-8")
    assert "Неподдерживаемый формат" in video_tools.transcribe_video("заметка.txt")


def test_list_videos(workspace):
    add_video(workspace, "b.mp4")
    add_video(workspace, "a.mkv")
    result = video_tools.list_videos()
    assert "a.mkv" in result and "b.mp4" in result


def test_list_videos_when_empty(workspace):
    assert "Видеозаписей нет" in video_tools.list_videos()


# --- запись результата ------------------------------------------------------------------

def test_transcript_lands_in_instructions_folder(workspace):
    video = add_video(workspace)
    path = files.write_transcript(str(video), TRANSCRIPT)

    assert os.path.dirname(path) == str(workspace["instructions"])
    assert path.endswith(f"урок{config.TRANSCRIPT_SUFFIX}.txt")
    assert open(path, encoding="utf-8").read() == TRANSCRIPT


def test_no_temp_files_left_behind(workspace):
    video = add_video(workspace)
    files.write_transcript(str(video), TRANSCRIPT)
    assert not [p for p in os.listdir(workspace["instructions"]) if p.endswith(".tmp")]


def test_stale_transcript_is_not_reused(workspace):
    """Видео перезалили — старая расшифровка больше не считается готовой."""
    video = add_video(workspace)
    files.write_transcript(str(video), TRANSCRIPT)
    assert files.transcript_is_fresh(str(video))

    future = time.time() + 60
    os.utime(video, (future, future))
    assert not files.transcript_is_fresh(str(video))


# --- жизненный цикл задачи --------------------------------------------------------------

def test_ready_transcript_short_circuits(workspace, monkeypatch):
    video = add_video(workspace)
    files.write_transcript(str(video), TRANSCRIPT)

    def fail(*args, **kwargs):
        raise AssertionError("расшифровка не должна запускаться повторно")

    monkeypatch.setattr(video_tools, "transcribe", fail)

    result = video_tools.transcribe_video("урок.mp4")
    assert "уже готова" in result
    assert f"урок{config.TRANSCRIPT_SUFFIX}.txt" in result


def test_start_then_poll_then_done(workspace, monkeypatch):
    add_video(workspace)
    release = threading.Event()

    def slow_transcribe(path, on_progress=None):
        on_progress(30.0, 100.0)
        release.wait(timeout=5)
        return TRANSCRIPT

    monkeypatch.setattr(video_tools, "transcribe", slow_transcribe)

    started = video_tools.transcribe_video("урок.mp4")
    assert "запущена" in started

    assert wait_until(lambda: (jobs.get_job("урок.mp4") or None) and jobs.get_job("урок.mp4").percent == 30)
    polled = video_tools.transcribe_video("урок.mp4")
    assert "ещё идёт" in polled and "30%" in polled

    release.set()
    assert wait_until(lambda: jobs.get_job("урок.mp4").status == jobs.DONE)
    assert "уже готова" in video_tools.transcribe_video("урок.mp4")


def test_second_video_is_refused_while_busy(workspace, monkeypatch):
    add_video(workspace, "урок.mp4")
    add_video(workspace, "второй.mp4")
    release = threading.Event()

    monkeypatch.setattr(video_tools, "transcribe",
                        lambda path, on_progress=None: (release.wait(timeout=5), TRANSCRIPT)[1])

    video_tools.transcribe_video("урок.mp4")
    assert wait_until(lambda: jobs.active_job() is not None)

    result = video_tools.transcribe_video("второй.mp4")
    assert "другая запись" in result
    assert "урок.mp4" in result
    release.set()


def test_repeat_call_does_not_start_second_job(workspace, monkeypatch):
    add_video(workspace)
    release = threading.Event()
    starts = []

    def slow_transcribe(path, on_progress=None):
        starts.append(path)
        release.wait(timeout=5)
        return TRANSCRIPT

    monkeypatch.setattr(video_tools, "transcribe", slow_transcribe)

    video_tools.transcribe_video("урок.mp4")
    assert wait_until(lambda: jobs.active_job() is not None)
    video_tools.transcribe_video("урок.mp4")
    release.set()
    assert wait_until(lambda: jobs.get_job("урок.mp4").status == jobs.DONE)
    assert len(starts) == 1


def test_failure_is_reported_then_retryable(workspace, monkeypatch):
    add_video(workspace)

    def boom(path, on_progress=None):
        raise RuntimeError("модель не загрузилась")

    monkeypatch.setattr(video_tools, "transcribe", boom)

    video_tools.transcribe_video("урок.mp4")
    assert wait_until(lambda: jobs.get_job("урок.mp4") and jobs.get_job("урок.mp4").status == jobs.FAILED)

    reported = video_tools.transcribe_video("урок.mp4")
    assert "не удалось" in reported and "модель не загрузилась" in reported
    # Сообщение об ошибке показывается один раз, дальше можно пробовать снова.
    assert jobs.get_job("урок.mp4") is None


def test_failed_job_leaves_no_transcript(workspace, monkeypatch):
    add_video(workspace)
    monkeypatch.setattr(video_tools, "transcribe",
                        lambda path, on_progress=None: (_ for _ in ()).throw(RuntimeError("сломалось")))

    video_tools.transcribe_video("урок.mp4")
    assert wait_until(lambda: jobs.get_job("урок.mp4") and jobs.get_job("урок.mp4").status == jobs.FAILED)
    assert os.listdir(workspace["instructions"]) == []


def test_percent_never_reports_hundred_while_running():
    job = jobs.Job(video="x.mp4")
    job.processed_seconds, job.total_seconds = 100.0, 100.0
    assert job.percent == 99
    job.status = jobs.DONE
    assert job.percent == 100


def test_percent_without_known_duration():
    assert jobs.Job(video="x.mp4").percent == 0
