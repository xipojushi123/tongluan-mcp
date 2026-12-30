# -*- coding: utf-8 -*-
"""桐鸾文档 /v1 HTTP 客户端：上传、轮询、下载、余额、用量。

只依赖 requests。所有错误统一为 TongluanError，保留服务端错误码
（insufficient_balance / too_many_active_tasks 等），便于 Agent 决策。
"""
from __future__ import annotations

import json
import os
import re
import tempfile
import time
from urllib.parse import unquote

import requests

from . import __version__

DEFAULT_BASE_URL = 'https://www.ivyivy.com.cn'
ALLOWED_TYPES = ('pdf2word', 'pdf_translate', 'word_translate')


class TongluanError(Exception):
    """API 调用错误（含服务端结构化错误码）。"""

    def __init__(self, message, code='api_error', http_status=None, payload=None):
        super().__init__(message)
        self.message = str(message)
        self.code = str(code or 'api_error')
        self.http_status = http_status
        self.payload = payload if isinstance(payload, dict) else {}

    def to_dict(self):
        out = {'ok': False, 'error': self.message, 'error_code': self.code}
        if self.http_status is not None:
            out['http_status'] = self.http_status
        for key, value in self.payload.items():
            if key in ('error', 'code'):
                continue
            out[key] = value
        return out


def _env_float(name, default):
    try:
        value = float(os.getenv(name, str(default)))
    except (TypeError, ValueError):
        return float(default)
    return value if value > 0 else float(default)


def _safe_filename(name):
    base = os.path.basename(str(name or '').replace('\\', '/')).strip()
    base = ''.join(ch for ch in base if ch >= ' ' and ch not in '<>:"|?*')
    return base[:200]


def _parse_content_disposition(header):
    if not header:
        return ''
    m = re.search(r"filename\*\s*=\s*utf-8''([^;]+)", header, re.I)
    if m:
        return _safe_filename(unquote(m.group(1).strip()))
    m = re.search(r'filename\s*=\s*"?([^";]+)"?', header, re.I)
    if m:
        return _safe_filename(unquote(m.group(1).strip()))
    return ''


class TongluanClient:
    """同步 HTTP 客户端。"""

    def __init__(self, base_url=None, api_key=None, session=None):
        self.base_url = (base_url or os.getenv('TONGLUAN_API_BASE') or DEFAULT_BASE_URL).strip().rstrip('/')
        self.api_key = (api_key if api_key is not None else os.getenv('TONGLUAN_API_KEY')) or ''
        self.session = session or requests.Session()
        self.timeout = _env_float('TONGLUAN_HTTP_TIMEOUT', 60)
        self.upload_timeout = _env_float('TONGLUAN_UPLOAD_TIMEOUT', 300)

    # ---- low level ----
    def _headers(self, extra=None):
        if not self.api_key.strip():
            raise TongluanError('未配置 API Key，请设置环境变量 TONGLUAN_API_KEY（sk_...）',
                                'missing_api_key')
        headers = {
            'Authorization': 'Bearer ' + self.api_key.strip(),
            'User-Agent': 'tongluan-mcp/' + __version__,
            'Accept': 'application/json',
        }
        if extra:
            headers.update(extra)
        return headers

    def _request(self, method, path, *, headers=None, timeout=None, **kwargs):
        url = self.base_url + path
        req_headers = self._headers(headers)
        # 只读 GET 遇到网关/nginx 临时 429/5xx 或断连自动重试；POST 不重试以免重复提交
        attempts = 3 if method.upper() == 'GET' else 1
        resp = None
        for attempt in range(attempts):
            try:
                resp = self.session.request(method, url, headers=req_headers,
                                            timeout=timeout or self.timeout, **kwargs)
            except requests.RequestException as exc:
                if attempt + 1 < attempts:
                    time.sleep(min(2.0, 0.5 * (2 ** attempt)))
                    continue
                raise TongluanError('无法连接桐鸾 API（%s）：%s' % (url, exc), 'network_error')
            if resp.status_code in (429, 502, 503, 504) and attempt + 1 < attempts:
                delay = min(3.0, 0.5 * (2 ** attempt))
                try:
                    retry_after = (resp.headers or {}).get('Retry-After')
                    if retry_after:
                        delay = min(3.0, max(0.2, float(retry_after)))
                except (TypeError, ValueError):
                    pass
                try:
                    resp.close()
                except Exception:
                    pass
                time.sleep(delay)
                continue
            break
        if resp.status_code >= 400:
            payload = {}
            try:
                body = resp.json()
                if isinstance(body, dict):
                    payload = body
            except Exception:
                payload = {}
            code = payload.get('code') or ('http_%d' % resp.status_code)
            message = payload.get('error') or (resp.text or '')[:300] or ('HTTP %d' % resp.status_code)
            raise TongluanError(message, code, resp.status_code, payload)
        return resp

    def _json(self, method, path, **kwargs):
        resp = self._request(method, path, **kwargs)
        try:
            return resp.json()
        except Exception:
            raise TongluanError('服务端返回了非 JSON 响应', 'invalid_response', resp.status_code)

    # ---- API ----
    def convert(self, file_path, kind='pdf2word', source_lang=None, target_lang=None,
                idempotency_key=None):
        if not os.path.isfile(file_path):
            raise TongluanError('文件不存在: %s' % file_path, 'file_not_found')
        name = os.path.basename(file_path)
        data = {'type': kind}
        if kind in ('pdf_translate', 'word_translate'):
            data['source_lang'] = (source_lang or 'en').strip().lower()
            data['target_lang'] = (target_lang or 'zh').strip().lower()
        extra = {}
        if idempotency_key:
            extra['Idempotency-Key'] = str(idempotency_key)
        if name.lower().endswith('.pdf'):
            mime = 'application/pdf'
        else:
            mime = 'application/vnd.openxmlformats-officedocument.wordprocessingml.document'
        with open(file_path, 'rb') as fh:
            files = {'file': (name, fh, mime)}
            return self._json('POST', '/v1/convert', data=data, files=files,
                              headers=extra, timeout=self.upload_timeout)

    def estimate_cost(self, file_path, kind='pdf2word'):
        """预估页数与费用（不创建任务/不冻结余额）。"""
        if not os.path.isfile(file_path):
            raise TongluanError('文件不存在: %s' % file_path, 'file_not_found')
        name = os.path.basename(file_path)
        if name.lower().endswith('.pdf'):
            mime = 'application/pdf'
        else:
            mime = 'application/vnd.openxmlformats-officedocument.wordprocessingml.document'
        with open(file_path, 'rb') as fh:
            files = {'file': (name, fh, mime)}
            return self._json('POST', '/v1/estimate', data={'type': kind}, files=files,
                              timeout=self.upload_timeout)

    def get_task(self, task_id):
        return self._json('GET', '/v1/tasks/%s' % str(task_id).strip())

    def download_result(self, task_id, output_dir, filename=None):
        """下载结果到 output_dir，返回 (本地路径, 文件名)。同名自动追加序号。"""
        resp = self._request('GET', '/v1/tasks/%s/result' % str(task_id).strip(),
                             stream=True, timeout=self.upload_timeout)
        try:
            name = _safe_filename(filename) or _parse_content_disposition(
                resp.headers.get('Content-Disposition')) or ('result_%s' % task_id)
            out_dir = os.path.abspath(os.path.expanduser(output_dir))
            os.makedirs(out_dir, exist_ok=True)
            dest = os.path.join(out_dir, name)
            if os.path.exists(dest):
                stem, ext = os.path.splitext(name)
                idx = 1
                while os.path.exists(os.path.join(out_dir, '%s(%d)%s' % (stem, idx, ext))):
                    idx += 1
                dest = os.path.join(out_dir, '%s(%d)%s' % (stem, idx, ext))
            fd, tmp_path = tempfile.mkstemp(prefix='.tongluan_dl_', dir=out_dir)
            try:
                with os.fdopen(fd, 'wb') as out:
                    for chunk in resp.iter_content(chunk_size=65536):
                        if chunk:
                            out.write(chunk)
                os.replace(tmp_path, dest)
            except Exception:
                try:
                    os.remove(tmp_path)
                except OSError:
                    pass
                raise
            return dest, os.path.basename(dest)
        finally:
            resp.close()

    def list_pdf_blocks(self, file_path, page=None):
        if not os.path.isfile(file_path):
            raise TongluanError('文件不存在: %s' % file_path, 'file_not_found')
        name = os.path.basename(file_path)
        data = {}
        if page is not None:
            data['page'] = str(page)
        with open(file_path, 'rb') as fh:
            files = {'file': (name, fh, 'application/pdf')}
            return self._json('POST', '/v1/repair/blocks', data=data, files=files,
                              timeout=self.upload_timeout)

    def repair_pdf(self, file_path, edits, output_path):
        if not os.path.isfile(file_path):
            raise TongluanError('文件不存在: %s' % file_path, 'file_not_found')
        if not isinstance(edits, list) or not edits:
            raise TongluanError('edits 不能为空', 'no_edits')
        name = os.path.basename(file_path)
        data = {'edits': json.dumps(edits, ensure_ascii=False)}
        with open(file_path, 'rb') as fh:
            files = {'file': (name, fh, 'application/pdf')}
            resp = self._request('POST', '/v1/repair', data=data, files=files,
                                 timeout=self.upload_timeout)
        out_dir = os.path.dirname(os.path.abspath(output_path))
        os.makedirs(out_dir, exist_ok=True)
        fd, tmp_path = tempfile.mkstemp(prefix='.tongluan_repair_', suffix='.pdf', dir=out_dir)
        try:
            with os.fdopen(fd, 'wb') as out:
                out.write(resp.content)
            os.replace(tmp_path, output_path)
        except Exception:
            try:
                os.remove(tmp_path)
            except OSError:
                pass
            raise
        warnings = []
        raw_warn = resp.headers.get('X-Repair-Warnings') or ''
        if raw_warn:
            try:
                warnings = json.loads(unquote(raw_warn))
            except Exception:
                warnings = []
        try:
            applied = int(resp.headers.get('X-Repair-Applied') or 0)
        except (TypeError, ValueError):
            applied = 0
        return {
            'ok': True,
            'saved_path': output_path,
            'applied': applied,
            'warnings': warnings if isinstance(warnings, list) else [],
            'source_filename': os.path.basename(output_path),
        }

    def get_balance(self):
        return self._json('GET', '/v1/balance')

    def get_usage(self, limit=20):
        try:
            limit = max(1, min(200, int(limit)))
        except (TypeError, ValueError):
            limit = 20
        return self._json('GET', '/v1/usage', params={'limit': limit})
