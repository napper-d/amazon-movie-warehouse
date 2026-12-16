"""Interactive Windows launcher for the existing SSH result receiver."""
import argparse
import ipaddress
import json
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from collector.core.utils.live_capture import atomic_json

MODES = {'1':('apply','下载并正式入库（写本机数据库）'),
         '2':('plan','下载并预检（不写数据库）'),
         '3':('download','只下载并校验（不连接数据库）')}


def defaults():
    key = Path.home()/'.ssh/id_ed25519'
    return dict(version=1,server='47.111.159.50',user='root',port=22,
        remote_root='/srv/collector',node_id='aliyun01',assignment_id='server1000_20261026',
        identity_file=str(key) if key.is_file() else '',local_root=str(ROOT/'downloads'),
        archive_root=str(ROOT.parent/'task2_page_collection/pages/remote'),max_bundles=0,min_free_gb=2,last_mode='apply',cleanup_remote=True,full_verify=False,pipeline_enabled=True)


def validate(settings):
    if set(settings)!=set(defaults()) or settings['version']!=1:
        raise ValueError('本机配置版本或字段不正确；请检查配置文件。')
    ipaddress.IPv4Address(settings['server'])
    if not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_-]*',settings['user']):
        raise ValueError('SSH 用户名格式不正确。')
    if type(settings['port']) is not int or not 1<=settings['port']<=65535:
        raise ValueError('SSH 端口应为 1–65535 的整数。')
    for name in ('node_id','assignment_id'):
        if not re.fullmatch(r'[A-Za-z0-9_-]{1,64}',settings[name]):
            raise ValueError('节点和分配编号只能包含字母、数字、下划线和连字符。')
    remote = settings['remote_root']
    if not re.fullmatch(r'/[A-Za-z0-9_./-]+',remote) or '..' in PurePosixPath(remote).parts:
        raise ValueError('服务器根目录应为不含空格和 .. 的 Linux 绝对路径。')
    if type(settings['max_bundles']) is not int or settings['max_bundles']<0:
        raise ValueError('新增下载包数应为不小于 0 的整数。')
    if type(settings['min_free_gb']) not in (int,float) or not 0<=settings['min_free_gb']<=10000:
        raise ValueError('磁盘储备应为 0–10000 GiB。')
    if settings['last_mode'] not in ('apply','plan','download'):
        raise ValueError('运行模式不正确。')
    if type(settings['cleanup_remote']) is not bool:
        raise ValueError('服务器自动清理必须为 true 或 false。')
    if type(settings['full_verify']) is not bool:
        raise ValueError('强制完整校验必须为 true 或 false。')
    if type(settings['pipeline_enabled']) is not bool:
        raise ValueError('流水线开关必须为 true 或 false。')
    for name in ('identity_file','local_root','archive_root'):
        if not isinstance(settings[name],str) or '\x00' in settings[name] or '\n' in settings[name]:
            raise ValueError('本机路径格式不正确。')
    if not settings['local_root'] or not settings['archive_root']:
        raise ValueError('下载和归档目录不能为空。')
    return settings


def load_settings(path):
    values = defaults()
    if path.exists():
        saved = json.loads(path.read_text('utf-8-sig'))
        if not isinstance(saved,dict) or set(saved)-set(values):
            raise ValueError('本机配置含未知字段；不要在配置中保存密码。')
        values.update(saved)
    return validate(values)


def save_settings(path,settings):
    atomic_json(path,validate(settings))


def assignments():
    choices = []
    paths = sorted((ROOT/'dispatches').glob('*/*/selection.json'),key=lambda p:p.stat().st_mtime,reverse=True)
    for path in paths:
        try:
            info = json.loads(path.read_text('utf-8'))
            target = info['target']
            suffix = '/'+info['node_id']+'/'+info['assignment_id']
            if not target['remote_directory'].endswith(suffix):
                continue
            choices.append(dict(server=target['server_ip'],user=target['ssh_user'],port=target['ssh_port'],
                node_id=info['node_id'],assignment_id=info['assignment_id'],
                remote_root=target['remote_directory'][:-len(suffix)],count=info['count']))
        except (KeyError,ValueError,TypeError):
            continue
    return choices


def edit(settings,input_fn,output):
    output('\n逐项修改：直接回车保留当前值；密钥路径输入 - 可改为自动认证。')
    labels = [('server','服务器 IPv4 地址'),('user','SSH 用户名'),('port','SSH 端口'),
        ('remote_root','服务器根目录'),('node_id','节点编号'),('assignment_id','任务分配编号'),
        ('identity_file','私钥文件（只记录路径）'),('max_bundles','本次最多新下载包数（0=全部）'),
        ('local_root','本机下载根目录'),('archive_root','本机统一归档根目录'),('min_free_gb','磁盘储备 GiB'),
        ('cleanup_remote','校验归档后自动清理服务器（true/false；预检始终保留）'),
        ('full_verify','强制完整校验（true/false；true 同时完整核验历史入库，false 允许有效历史凭证复用）'),
        ('pipeline_enabled','流水线并发（true/false；false 按小批顺序执行）')]
    changed = dict(settings)
    for key,label in labels:
        while True:
            text = input_fn(f'{label} [{changed[key] or "自动"}]：').strip()
            if not text:
                break
            candidate = dict(changed)
            try:
                if key in ('port','max_bundles'):
                    candidate[key] = int(text)
                elif key=='min_free_gb':
                    candidate[key] = float(text)
                elif key in ('cleanup_remote','full_verify','pipeline_enabled'):
                    if text.lower() not in ('true','false'):
                        raise ValueError('请输入 true 或 false。')
                    candidate[key] = text.lower()=='true'
                elif key in ('identity_file','local_root','archive_root'):
                    candidate[key] = '' if key=='identity_file' and text=='-' else str(Path(text.strip('"')).expanduser().resolve())
                else:
                    candidate[key] = text
                validate(candidate)
                if key=='identity_file' and candidate[key] and not Path(candidate[key]).is_file():
                    raise ValueError('私钥文件不存在，请重新输入，或输入 - 使用自动认证。')
                changed = candidate
                break
            except ValueError as exc:
                output(f'输入无效：{exc}')
    return changed


def command(settings,action):
    common = ['--server',settings['server'],'--user',settings['user'],'--port',str(settings['port'])]
    if settings['identity_file']:
        common += ['--identity-file',settings['identity_file']]
    if action in ('key-install','key-check'):
        return [sys.executable,'-u',str(ROOT/'tools/ssh_key_setup.py'),*common,*(['--check-only'] if action=='key-check' else [])]
    if action not in ('apply','plan','download'):
        raise ValueError('未知操作。')
    args = [sys.executable,'-u',str(ROOT/'tools/pull_results.py'),*common,
        '--remote-root',settings['remote_root'],'--node-id',settings['node_id'],'--assignment-id',settings['assignment_id'],
        '--local-root',settings['local_root'],'--archive-root',settings['archive_root'],
        '--max-bundles',str(settings['max_bundles']),'--min-free-gb',str(settings['min_free_gb'])]
    if action=='plan':
        args += ['--plan-only']
    elif action=='download':
        args += ['--download-only']
    if not settings['cleanup_remote']:
        args += ['--keep-remote']
    if settings['full_verify']:
        args += ['--full-verify']
    if not settings['pipeline_enabled']:
        args += ['--no-pipeline']
    return args


def summary(settings,output):
    local = Path(settings['local_root'])/settings['server']/settings['node_id']/settings['assignment_id']
    report = local/'pull.latest.json'
    if not report.exists():
        output(f'本任务还没有本机回收报告：{report}')
        return
    try:
        value = json.loads(report.read_text('utf-8'))
        output(f'\n最近回收：{value.get("finished_at",value.get("started_at",""))}')
        states = {'verified':'已入库并核验通过','downloaded':'已下载并校验','planned':'入库预检通过',
                  'waiting_for_ready':'服务器尚无完成包','failed':'本次未完成','downloading':'正在下载或上次未正常收尾',
                  'importing':'按包入库中','committed':'所有包已提交，等待核验','interrupted':'入库已中断，可按包恢复',
                  'checking_database':'下载前检查本机数据库连接'}
        states.update(verifying='入库已提交，正在核验',verification_failed='入库已提交，后续核验未通过')
        states['up_to_date']='本轮无新增待处理包，已复用历史核验'
        output('结果：'+states.get(value.get('state'),str(value.get('state'))))
        if 'history_reuse' in value:
            history=value['history_reuse']
            output(f'历史核验复用：{history["packages"]} 包、{history["records"]} 条；'
                   f'本轮处理/核验：{history["current_packages"]} 包、{history["current_records"]} 条')
        output(f'服务器完成包：{value.get("remote_ready_bundles","未知")}；本次新下载：{value.get("downloaded_bundles","未知")}')
        if 'bundle_validation' in value:
            validation=value['bundle_validation']
            output(f'校验：本次全检 {validation.get("full_checks",0)} 包，复用历史包校验 {validation.get("persistent_bundle_hits",0)} 包，'
                   f'复用历史归档校验 {validation.get("persistent_archive_hits",0)} 包')
        if 'cleanup' in value:
            gc = value['cleanup']
            output(f'服务器清理：已回收 {gc["completed_bundles"]} 包，排队 {gc["queued_bundles"]} 包；'
                   f'已确认包累计释放 {gc["acknowledged_freed_bytes"]/1024**3:.2f} GiB')
            if 'server_free_bytes' in gc:
                output(f'服务器剩余空间：{gc["server_free_bytes"]/1024**3:.2f} GiB')
        if 'database' in value:
            db = value['database']
            output(f'新增采集尝试：{db["inserted_attempts"]}；复用：{db["reused_attempts"]}；新增快照证据：{db["inserted_evidence"]}')
            if db.get('commit_unit')=='bundle':
                output(f'按包断点：已提交/确认 {db["completed_packages"]}/{db["total_packages"]} 包，'
                       f'{db["committed_records"]} 条；跳过此前已入库 {db["skipped_packages"]} 包')
        if 'plan' in value:
            p = value['plan']
            output(f'预检条数：{p["records"]}；待新增：{p["new_records"]}；已入库：{p["already_imported"]}')
        if 'assignment_progress' in value:
            p = value['assignment_progress']
            output(f'分配进度：待回传 {p["reserved"]}，已入库 {p["imported"]}，已释放 {p["released"]}')
        if 'verification' in value:
            v = value['verification']
            output(f'核验：{v["records"]} 条记录，{v["local_paths_and_hashes_verified"]} 份快照路径与哈希通过')
            labels = {'success':'成功','http_404':'404','manual_review':'待复核'}
            output('队列状态：'+'，'.join(f'{labels.get(k,k)} {n}' for k,n in v['queue_statuses'].items()))
        if 'error' in value:
            output('原因：'+value['error'])
            if value.get('failed_stage')=='database_connection_check':
                output('本次在下载前停止，尚未查询服务器或提交清理确认；本机缓存和服务器结果保持。')
            db_report = local/'import.latest.json'
            if db_report.exists():
                output(f'入库阶段报告：{db_report}（用于确认是否已提交；失败不一定表示已回滚）')
        output(f'完整报告：{report}')
    except (ValueError,KeyError,TypeError) as exc:
        output(f'报告暂不可读：{exc}；请保留文件 {report}')


def menu(path,input_fn=input,run_fn=subprocess.run,output=print):
    settings = load_settings(path)
    while True:
        default = next(k for k,(mode,_) in MODES.items() if mode==settings['last_mode'])
        output('\n========== 服务器结果拉取与本机入库 ==========')
        output(f'服务器：{settings["user"]}@{settings["server"]}:{settings["port"]}')
        output(f'任务：{settings["node_id"]} / {settings["assignment_id"]}')
        output('本次新增下载：'+('全部完成包' if settings['max_bundles']==0 else f'最多 {settings["max_bundles"]} 包'))
        output('服务器自动清理：'+('开启（完整归档后；预检除外）' if settings['cleanup_remote'] else '关闭'))
        output('校验方式：'+('强制完整校验' if settings['full_verify'] else '快速复核，复用未变更文件的历史校验'))
        output(f'认证：{settings["identity_file"] or "自动密钥 / SSH 密码"}')
        for key,(_,label) in MODES.items():
            output(f'  {key}. {label}'+(' [回车默认]' if key==default else ''))
        output('  4. 修改服务器、任务和下载选项\n  5. 从本机已分配任务选择\n  6. 安装 SSH 公钥\n  7. 检查密钥登录\n  8. 查看上次回收结果\n  0. 退出')
        try:
            choice = input_fn(f'请选择 [{default}]：').strip() or default
            if choice=='0':
                return 0
            if choice=='4':
                settings = edit(settings,input_fn,output)
                save_settings(path,settings)
                output(f'配置已保存：{path}')
                continue
            if choice=='5':
                choices = assignments()
                if not choices:
                    output('没有发现本机分配记录，可用选项 4 手动填写。')
                    continue
                output('\n请选择任务（0 返回）：')
                for number,entry in enumerate(choices,1):
                    output(f'  {number}. {entry["server"]} / {entry["node_id"]} / {entry["assignment_id"]}（{entry["count"]} 条）')
                selected = input_fn('任务序号：').strip()
                if selected=='0':
                    continue
                if not selected.isdigit() or not 1<=int(selected)<=len(choices):
                    output('任务序号无效。')
                    continue
                entry = dict(choices[int(selected)-1]); entry.pop('count')
                candidate = dict(settings,**entry)
                validate(candidate)
                settings = candidate
                save_settings(path,settings)
                output('已切换任务并保存配置。')
                continue
            if choice=='8':
                summary(settings,output)
                continue
            if choice in MODES:
                action,label = MODES[choice]
                settings['last_mode'] = action
                save_settings(path,settings)
                output(f'\n开始：{label}。本次只回收当前完成包，执行结束后返回菜单。')
            elif choice in ('6','7'):
                action = 'key-install' if choice=='6' else 'key-check'
                output('\n仅配置 / 检查 SSH 登录。服务器密码或密钥口令会由 SSH 在终端中询问，不会保存。')
            else:
                output('请输入菜单中的数字。')
                continue
            result = run_fn(command(settings,action),check=False)
            output('\n操作完成。' if result.returncode==0 else f'\n操作未完成（退出码 {result.returncode}），请查看上面的错误。')
            if choice in MODES:
                summary(settings,output)
        except (EOFError,KeyboardInterrupt):
            output('\n已退出交互入口。')
            return 0
        except (ValueError,OSError) as exc:
            output(f'操作未完成：{exc}')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--settings-file',type=Path,default=ROOT/'.local/pull-settings.json')
    parser.add_argument('--check-config',action='store_true')
    args = parser.parse_args()
    path = args.settings_file.expanduser().resolve()
    if args.check_config:
        print(json.dumps(dict(valid=True,settings_file=str(path),settings=load_settings(path)),ensure_ascii=False,indent=2))
        return 0
    return menu(path)


if __name__=='__main__':
    try:
        raise SystemExit(main())
    except (ValueError,OSError) as exc:
        print(f'启动失败：{exc}',file=sys.stderr)
        raise SystemExit(1)
