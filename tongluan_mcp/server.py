# -*- coding: utf-8 -*-
"""MCP tools：把 /v1 转换、查询、下载、余额封装为 Agent 可直接调用的工具。

运行（stdio）：
    TONGLUAN_API_KEY=sk_... tongluan-mcp
或：
    python -m tongluan_mcp
"""
from __future__ import annotations

import argparse
import json
import os
import time
from typing import Any

from mcp.server.fastmcp import FastMCP

from .client import ALLOWED_TYPES, DEFAULT_BASE_URL, TongluanClient, TongluanError

LANG_CODES = ('zh', 'en', 'ja', 'ko', 'fr', 'de', 'es', 'ru', 'pt', 'it', 'ar', 'hi')
_TRANSIENT_CODES = ('network_error', 'http_429', 'http_502', 'http_503', 'http_504')

mcp = FastMCP(
    'tongluan-mcp',
    instructions=(
        '桐鸾文档转换/翻译 API。典型流程：先 get_balance / estimate_cost(file_path, type) '
        '确认余额与费用；调用 translate_document(file_path, type=...) 提交本地文件，拿到 task_id；'
        '再调用 wait_for_result(task_id) 等待完成并把结果下载到本地。'
        '按成功页数计费（PDF转Word 0.10 元/页，PDF翻译/Word翻译 0.20 元/页），'
        '任务失败或超时不扣费。注意：提交的文件会上传到桐鸾服务端处理。'
    ),
)

_client: TongluanClient | None = None


def get_client() -> TongluanClient:
    global _client
    if _client is None:
        _client = TongluanClient(
            base_url=os.getenv('TONGLUAN_API_BASE') or DEFAULT_BASE_URL,
            api_key=os.getenv('TONGLUAN_API_KEY') or '',
        )
    return _client


def set_client(client: TongluanClient | None) -> None:
    """测试/嵌入时注入客户端。"""
    global _client
    _client = client


def _max_local_upload_mb():
    try:
        return float(os.getenv('TONGLUAN_MAX_UPLOAD_MB', '30'))
    except (TypeError, ValueError):
        return 30.0


def _allowed_dirs():
    """返回允许读取的本地目录 realpath 列表；None 表示不限制（TONGLUAN_ALLOWED_DIRS=*）。"""
    raw = (os.getenv('TONGLUAN_ALLOWED_DIRS') or '').strip()
    if raw == '*':
        return None
    if raw:
        parts = [p.strip() for p in raw.replace(',', os.pathsep).split(os.pathsep) if p.strip()]
        return [os.path.realpath(os.path.expanduser(p)) for p in parts]
    home = os.path.realpath(os.path.expanduser('~'))
    cwd = os.path.realpath(os.getcwd())
    dirs = []
    # 从用户家目录启动客户端（如某些全局配置）时不放开整个家目录，只留常用文档目录
    if cwd != home:
        dirs.append(cwd)
    for sub in ('Downloads', 'Documents', 'Desktop'):
        path = os.path.realpath(os.path.join(home, sub))
        if os.path.isdir(path):
            dirs.append(path)
    return dirs


def _is_within(real_path, root):
    try:
        return (os.path.commonpath([os.path.normcase(real_path), os.path.normcase(root)])
                == os.path.normcase(root))
    except ValueError:
        return False


def _validate_local_file(file_path, kind):
    """校验待上传的本地文件：目录白名单、存在性、大小、扩展名。返回 (real_path, error)。"""
    if not str(file_path or '').strip():
        return None, {'ok': False, 'error': 'file_path 不能为空', 'error_code': 'file_not_found'}
    real = os.path.realpath(os.path.expanduser(str(file_path)))
    allowed = _allowed_dirs()
    if allowed is not None and not any(_is_within(real, root) for root in allowed):
        return None, {
            'ok': False,
            'error': '文件路径不在允许目录内：%s' % real,
            'error_code': 'path_not_allowed',
            'allowed_dirs': allowed,
            'hint': '为避免 Agent 误上传敏感文件，MCP 默认只允许当前工作目录及 下载/文档/桌面。'
                    '如需其他目录请设置环境变量 TONGLUAN_ALLOWED_DIRS'
                    '（多个目录用 ; 或 , 分隔；* 表示不限制）。',
        }
    if not os.path.isfile(real):
        return None, {'ok': False, 'error': '文件不存在: %s' % real, 'error_code': 'file_not_found'}
    size_mb = os.path.getsize(real) / (1024.0 * 1024.0)
    max_mb = _max_local_upload_mb()
    if size_mb > max_mb:
        return None, {'ok': False, 'error': '文件超过 %.0fMB 上限（当前 %.1fMB）' % (max_mb, size_mb),
                      'error_code': 'file_too_large',
                      'size_mb': round(size_mb, 2), 'max_mb': max_mb}
    ext = os.path.splitext(real)[1].lower()
    expect = '.pdf' if kind in ('pdf2word', 'pdf_translate') else '.docx'
    if ext != expect:
        return None, {'ok': False, 'error': '该类型仅支持 %s 文件（当前 %s）' % (expect, ext or '无扩展名'),
                      'error_code': 'invalid_file_type'}
    return real, None


def _validate_local_output(output_path):
    """校验输出路径在允许目录内（防 Agent 任意写文件）。返回 (real_path, error)。"""
    real = os.path.realpath(os.path.expanduser(str(output_path)))
    allowed = _allowed_dirs()
    if allowed is not None and not any(_is_within(real, root) for root in allowed):
        return None, {
            'ok': False,
            'error': '输出路径不在允许目录内：%s' % real,
            'error_code': 'path_not_allowed',
            'allowed_dirs': allowed,
        }
    if os.path.isdir(real):
        return None, {'ok': False, 'error': '输出路径是目录: %s' % real,
                      'error_code': 'invalid_output_path'}
    return real, None


def _default_edited_path(file_path):
    stem, ext = os.path.splitext(file_path)
    candidate = stem + '_edited' + (ext or '.pdf')
    if not os.path.exists(candidate):
        return candidate
    idx = 1
    while os.path.exists('%s_edited(%d)%s' % (stem, idx, ext or '.pdf')):
        idx += 1
    return '%s_edited(%d)%s' % (stem, idx, ext or '.pdf')


def _default_output_dir() -> str:
    env = (os.getenv('TONGLUAN_OUTPUT_DIR') or '').strip()
    if env:
        return os.path.abspath(os.path.expanduser(env))
    home = os.path.expanduser('~')
    downloads = os.path.join(home, 'Downloads')
    return os.path.join(downloads if os.path.isdir(downloads) else home, 'tongluan')


def _internal_error(exc):
    return {'ok': False, 'error': str(exc)[:500], 'error_code': 'mcp_internal_error'}


def _wait_timeout_result(task_id, last):
    last = last or {}
    return {
        'ok': False,
        'task_id': last.get('task_id', task_id),
        'status': last.get('status', 'unknown'),
        'progress': last.get('progress', 0),
        'message': last.get('message', ''),
        'error': '等待超时，任务仍在处理中（未失败、未重复扣费）',
        'error_code': 'wait_timeout',
        'still_processing': True,
        'hint': '可再次调用 wait_for_result(task_id, timeout_sec=...) 或 get_task(task_id) 继续查询',
    }


@mcp.tool()
def estimate_cost(file_path: str, type: str = 'pdf2word') -> dict[str, Any]:
    """提交前预估页数与费用（不创建任务、不冻结余额）。

    计费：PDF 转 Word 0.10 元/页；PDF 翻译 / Word 翻译 0.20 元/页；按成功页数扣费，失败不计费。
    返回 pages / unit_fen / amount_fen / cost_yuan / available_fen / sufficient_balance / within_page_limit。
    """
    try:
        kind = (type or 'pdf2word').strip().lower()
        if kind not in ALLOWED_TYPES:
            return {'ok': False, 'error': 'type 仅支持: %s' % ', '.join(ALLOWED_TYPES),
                    'error_code': 'invalid_type'}
        path, err = _validate_local_file(file_path, kind)
        if err:
            return err
        res = get_client().estimate_cost(path, kind=kind)
        out = {'ok': True}
        out.update(res)
        return out
    except TongluanError as exc:
        return exc.to_dict()
    except Exception as exc:  # noqa: BLE001
        return _internal_error(exc)


@mcp.tool()
def translate_document(file_path: str, type: str = 'pdf2word',
                       source_lang: str = 'en', target_lang: str = 'zh',
                       idempotency_key: str = '') -> dict[str, Any]:
    """提交本地 PDF / Word 文件创建转换或翻译任务，返回 task_id 与预估费用（单位：分）。

    Args:
        file_path: 本机文件绝对路径。pdf2word / pdf_translate 需 .pdf；word_translate 需 .docx。
            默认只允许读取当前工作目录及 下载/文档/桌面（可用 TONGLUAN_ALLOWED_DIRS 调整）。
            计费：PDF 转 Word 0.10 元/页；PDF 翻译 / Word 翻译 0.20 元/页，成功才扣费；可先用 estimate_cost 预估。
        type: pdf2word（PDF 转 Word）、pdf_translate（PDF 原位翻译）、word_translate（Word 翻译）。
        source_lang: 翻译类源语言，默认 en（仅翻译类使用）。
        target_lang: 翻译类目标语言，默认 zh（仅翻译类使用）。
        idempotency_key: 可选幂等键；相同 key 24 小时内重复提交返回同一任务，不重复冻结费用。
    """
    try:
        kind = (type or 'pdf2word').strip().lower()
        if kind not in ALLOWED_TYPES:
            return {'ok': False, 'error': 'type 仅支持: %s' % ', '.join(ALLOWED_TYPES),
                    'error_code': 'invalid_type'}
        path, err = _validate_local_file(file_path, kind)
        if err:
            return err
        sl, tl = source_lang, target_lang
        if kind in ('pdf_translate', 'word_translate'):
            sl = (source_lang or 'en').strip().lower()
            tl = (target_lang or 'zh').strip().lower()
            if sl not in LANG_CODES or tl not in LANG_CODES:
                return {'ok': False, 'error': 'source_lang / target_lang 仅支持: %s' % ', '.join(LANG_CODES),
                        'error_code': 'invalid_lang'}
            if sl == tl:
                return {'ok': False, 'error': 'source_lang 与 target_lang 不能相同',
                        'error_code': 'invalid_lang'}
        res = get_client().convert(path, kind=kind, source_lang=sl, target_lang=tl,
                                   idempotency_key=idempotency_key or None)
        out = {'ok': True}
        out.update(res)
        amount = res.get('amount_fen')
        if isinstance(amount, (int, float)):
            out['cost_yuan'] = round(amount / 100.0, 2)
        out['next_step'] = '调用 wait_for_result(task_id="%s") 等待完成并下载结果' % res.get('task_id')
        return out
    except TongluanError as exc:
        return exc.to_dict()
    except Exception as exc:  # noqa: BLE001
        return _internal_error(exc)


@mcp.tool()
def get_task(task_id: str) -> dict[str, Any]:
    """查询任务状态：status（queued/running/completed/failed）、progress、pages、charged_fen、error。"""
    try:
        res = get_client().get_task(task_id)
        out = {'ok': True}
        out.update(res)
        return out
    except TongluanError as exc:
        return exc.to_dict()
    except Exception as exc:  # noqa: BLE001
        return _internal_error(exc)


@mcp.tool()
def wait_for_result(task_id: str, timeout_sec: int = 600,
                    output_dir: str = '', poll_interval_sec: float = 0) -> dict[str, Any]:
    """等待任务完成并下载结果到本地。成功返回 saved_path；失败或超时返回结构化原因。

    Args:
        task_id: translate_document 返回的任务 ID。
        timeout_sec: 最长等待时间（秒），默认 600。PDF 翻译大文件可能更久，可加大。
        output_dir: 结果保存目录；留空则用 TONGLUAN_OUTPUT_DIR 或 ~/Downloads/tongluan。
        poll_interval_sec: 轮询间隔（秒）；0 表示自动退避（1s 起，最大 5s）。
    """
    try:
        client = get_client()
        deadline = time.monotonic() + max(1.0, float(timeout_sec or 600))
        interval = float(poll_interval_sec) if poll_interval_sec and poll_interval_sec > 0 else 1.0
        out_dir = (output_dir or '').strip() or _default_output_dir()
        last = None
        while True:
            try:
                last = client.get_task(task_id)
            except TongluanError as exc:
                # 网关/网络临时错误不立即失败，退避后继续等到 deadline
                if exc.code not in _TRANSIENT_CODES:
                    raise
                if time.monotonic() >= deadline:
                    return _wait_timeout_result(task_id, last)
                remaining = deadline - time.monotonic()
                time.sleep(min(max(interval, 0.2), remaining))
                interval = min(interval * 1.5, 5.0)
                continue
            status = last.get('status')
            if status == 'completed':
                dest, name = client.download_result(
                    task_id, out_dir, filename=last.get('result_filename'))
                return {
                    'ok': True,
                    'task_id': last.get('task_id', task_id),
                    'status': 'completed',
                    'saved_path': dest,
                    'result_filename': name,
                    'pages': last.get('pages'),
                    'amount_fen': last.get('amount_fen'),
                    'charged_fen': last.get('charged_fen'),
                }
            if status == 'failed':
                res = {
                    'ok': False,
                    'task_id': last.get('task_id', task_id),
                    'status': 'failed',
                    'error': last.get('error') or '任务失败',
                    'error_code': 'task_failed',
                    'charged_fen': last.get('charged_fen', 0),
                    'message': '任务失败，冻结金额已释放，不计费',
                }
                return res
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return _wait_timeout_result(task_id, last)
            time.sleep(min(interval, remaining))
            interval = min(interval * 1.5, 5.0)
    except TongluanError as exc:
        return exc.to_dict()
    except Exception as exc:  # noqa: BLE001
        return _internal_error(exc)


@mcp.tool()
def list_pdf_blocks(file_path: str, page: int = 0) -> dict[str, Any]:
    """列出 PDF 文本块（page 为 1 起始页码；0 表示从第 1 页起扫描，最多 500 块）。

    返回每块的 id、page、bbox([x0,y0,x1,y1])、text、font_size、color、align，用于精修定位。
    """
    try:
        path, err = _validate_local_file(file_path, 'pdf2word')
        if err:
            return err
        res = get_client().list_pdf_blocks(path, page=(int(page) if page else None))
        out = {'ok': True}
        out.update(res)
        return out
    except TongluanError as exc:
        return exc.to_dict()
    except Exception as exc:  # noqa: BLE001
        return _internal_error(exc)


@mcp.tool()
def replace_pdf_text(file_path: str, edits: list[dict[str, Any]],
                     output_path: str = '') -> dict[str, Any]:
    """对 PDF 做块级文字替换，生成新 PDF（不覆盖源文件），返回 saved_path。

    Args:
        file_path: 源 PDF 本地路径（受 TONGLUAN_ALLOWED_DIRS 限制）。
        edits: 编辑列表 [{"page": 1, "bbox": [x0,y0,x1,y1], "new_text": "新文字"}]；
            bbox 来自 list_pdf_blocks 的返回；new_text 为空字符串表示只擦除。
        output_path: 输出 PDF 路径（需在允许目录内）；留空则写到源文件同目录的 *_edited.pdf。
    """
    try:
        path, err = _validate_local_file(file_path, 'pdf2word')
        if err:
            return err
        if not isinstance(edits, list) or not edits:
            return {'ok': False, 'error': 'edits 不能为空', 'error_code': 'no_edits'}
        if output_path:
            out, err = _validate_local_output(output_path)
            if err:
                return err
        else:
            out = _default_edited_path(path)
            out, err = _validate_local_output(out)
            if err:
                return err
        if os.path.abspath(out) == os.path.abspath(path):
            return {'ok': False, 'error': '输出路径不能与源文件相同',
                    'error_code': 'output_same_as_input'}
        res = get_client().repair_pdf(path, edits, out)
        return res
    except TongluanError as exc:
        return exc.to_dict()
    except Exception as exc:  # noqa: BLE001
        return _internal_error(exc)


@mcp.tool()
def get_balance() -> dict[str, Any]:
    """查询 API 账户余额（balance_fen / held_fen / available_fen，单位：分）。提交任务前建议先查。"""
    try:
        res = get_client().get_balance()
        out = {'ok': True}
        out.update(res)
        for key in ('balance_fen', 'held_fen', 'available_fen'):
            if isinstance(res.get(key), (int, float)):
                out[key.replace('_fen', '_yuan')] = round(res[key] / 100.0, 2)
        return out
    except TongluanError as exc:
        return exc.to_dict()
    except Exception as exc:  # noqa: BLE001
        return _internal_error(exc)


@mcp.tool()
def get_usage(limit: int = 20) -> dict[str, Any]:
    """查询最近扣费流水（按成功任务记录，含 pages、amount_fen、status）。"""
    try:
        res = get_client().get_usage(limit=limit)
        out = {'ok': True}
        out.update(res)
        return out
    except TongluanError as exc:
        return exc.to_dict()
    except Exception as exc:  # noqa: BLE001
        return _internal_error(exc)


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog='tongluan-mcp',
        description='桐鸾文档 API MCP Server（stdio）。需环境变量 TONGLUAN_API_KEY。')
    parser.add_argument('--check', action='store_true',
                        help='检查 API Key 与服务连通性（查询余额）后退出')
    args = parser.parse_args(argv)
    if args.check:
        res = get_balance()
        print(json.dumps(res, ensure_ascii=False, indent=2))
        raise SystemExit(0 if res.get('ok') else 1)
    mcp.run(transport='stdio')


if __name__ == '__main__':
    main()
