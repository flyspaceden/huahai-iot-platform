#!/usr/bin/env python3
"""只读比较已运行 systemd API 和资料任务的启动环境；不读取密钥或调用服务。"""
from __future__ import annotations

import argparse
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
from uuid import UUID

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from huahai_iot_farm.lab_document_provider import build_lab_document_provider_from_env
from huahai_iot_farm.lab_document_worker import extractor_profile

LAB_FLAGS = ('HUAI_FARM_LAB_VISION_ENABLED', 'HUAI_FARM_LAB_EXTERNAL_PROCESSING_APPROVED')
VISION_KEYS = ('HUAI_SENSOR_VISION_ENABLED', 'HUAI_SENSOR_VISION_API',
               'HUAI_SENSOR_VISION_ENDPOINT', 'HUAI_SENSOR_VISION_ALLOWED_ORIGIN',
               'HUAI_SENSOR_VISION_MODEL', 'HUAI_SENSOR_VISION_KEY_FILE')
KEYS = frozenset((*LAB_FLAGS, *VISION_KEYS, 'HUAI_FARM_TASK_COMPANY_ID'))


class CheckError(Exception):
    pass


def profile(env):
    flags = [env.get(key, '').strip().casefold() for key in LAB_FLAGS]
    if any(flag not in ('true', 'false') for flag in flags):
        raise CheckError('资料识图开关缺失或格式无效')
    if flags == ['false', 'false']:
        provider = None
    elif flags != ['true', 'true']:
        raise CheckError('资料识图开关与外部处理授权不一致')
    else:
        if env.get('HUAI_SENSOR_VISION_ENABLED', '').strip().casefold() != 'true':
            raise CheckError('资料识图已启用，但共用识图开关未启用')
        if any(not env.get(key, '').strip() for key in VISION_KEYS):
            raise CheckError('资料识图配置不完整')
        try:
            provider = build_lab_document_provider_from_env(environ=env)
        except Exception:
            raise CheckError('资料识图配置无效') from None
        if provider is None:
            raise CheckError('资料识图服务不可用')
    return extractor_profile(SimpleNamespace(lab_document_provider=provider))


def systemd_pid(unit):
    if not unit.endswith('.service') or '/' in unit or unit.startswith('-'):
        raise CheckError('服务名称无效')
    try:
        result = subprocess.run(['systemctl', 'show', '--property=MainPID', '--value', unit],
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=5, check=True)
        pid = int(result.stdout.strip())
        if pid <= 0:
            raise ValueError
        return pid
    except (OSError, ValueError, subprocess.SubprocessError):
        raise CheckError('无法取得运行中的服务进程') from None


def start_time(pid):
    try:
        return Path(f'/proc/{pid}/stat').read_bytes().rsplit(b')', 1)[1].split()[19]
    except (OSError, IndexError):
        raise CheckError('无法验证服务进程身份') from None


def read_unit(unit, role):
    pid = systemd_pid(unit)
    initial = start_time(pid)
    try:
        command = Path(f'/proc/{pid}/cmdline').read_bytes().split(b'\0')
        required = ([b'huahai_iot_admin.production:create_production_admin_app'] if role == 'api'
                    else [b'huahai_iot_farm.runtime_tasks', b'--task', b'lab-documents', b'--execute'])
        if not all(token in command for token in required):
            raise CheckError('服务进程不是预期的 API 或资料任务')
        if role == 'worker':
            allowed = {b'--task', b'--company-id', b'--actor-id', b'--interval-seconds', b'--execute'}
            if (any(token.startswith(b'--') and token not in allowed for token in command)
                    or any(command.count(token) != 1 for token in allowed)
                    or command[command.index(b'--task') + 1] != b'lab-documents'):
                raise CheckError('资料任务启动参数无法验证')
        env = {}
        for entry in Path(f'/proc/{pid}/environ').read_bytes().split(b'\0'):
            key, sep, value = entry.partition(b'=')
            try:
                name = key.decode('ascii')
            except UnicodeDecodeError:
                continue
            if sep and name in KEYS:
                if name in env:
                    raise CheckError('服务启动环境包含重复配置')
                try:
                    env[name] = value.decode('utf-8')
                except UnicodeDecodeError:
                    raise CheckError('服务启动配置编码无效') from None
    except OSError:
        raise CheckError('无法读取服务启动环境，请检查进程权限') from None
    if systemd_pid(unit) != pid or start_time(pid) != initial:
        raise CheckError('检查期间服务进程已变化，请重试')
    if role == 'worker':
        try:
            company_argument = command[command.index(b'--company-id') + 1].decode('ascii')
            if UUID(company_argument) != UUID(env.get('HUAI_FARM_TASK_COMPANY_ID', '')):
                raise ValueError
        except (ValueError, IndexError, UnicodeDecodeError):
            raise CheckError('资料任务公司身份与实际启动参数不一致') from None
    return env, pid, initial


def compare(api, workers):
    expected = profile(api)
    companies = set()
    for worker in workers:
        try:
            company = UUID(worker.get('HUAI_FARM_TASK_COMPANY_ID', '').strip())
        except ValueError:
            raise CheckError('资料任务公司身份无效') from None
        if company in companies:
            raise CheckError('资料任务公司身份重复')
        companies.add(company)
        if profile(worker) != expected:
            raise CheckError('API 与资料任务的提取配置不一致')
    if not companies:
        raise CheckError('至少需要检查一个资料任务')
    return len(companies)


def main():
    parser = argparse.ArgumentParser(description='比较正在运行的 API 和各公司资料任务的提取配置')
    parser.add_argument('--api-unit', required=True)
    parser.add_argument('--worker-unit', action='append', required=True)
    args = parser.parse_args()
    try:
        if sys.platform != 'linux' or not Path('/run/systemd/system').is_dir():
            raise CheckError('必须在目标 Linux systemd 环境运行')
        if len(set(args.worker_unit)) != len(args.worker_unit) or args.api_unit in args.worker_unit:
            raise CheckError('服务名称重复')
        snapshots = [(args.api_unit, read_unit(args.api_unit, 'api'))]
        snapshots.extend((unit, read_unit(unit, 'worker')) for unit in args.worker_unit)
        count = compare(snapshots[0][1][0], [snapshot[0] for _, snapshot in snapshots[1:]])
        for unit, (_, pid, initial) in snapshots:
            if systemd_pid(unit) != pid or start_time(pid) != initial:
                raise CheckError('检查期间服务进程已变化，请重试')
    except CheckError as error:
        print(f'检查未通过：{error}', file=sys.stderr)
        return 1
    print(f'检查通过：API 与 {count} 个公司资料任务的提取配置一致。')
    print('这不是启动前门禁：任务可能已领队列；只能在禁止入队与领取的隔离环境检查。')
    print('另须确认进程运行的代码版本一致、覆盖所有公司；未检查密钥和服务可用性。')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
