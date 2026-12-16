"""Bounded retries for opening a connection, never for SQL or COMMIT."""
import time

from tools.pull_progress import emit


class DatabaseConnectionTimeout(RuntimeError):
    pass


class RetryingConnect:
    def __init__(self, connect, *, attempts=3, delays=(5,10), sleep=None, output=emit):
        if attempts<1 or len(delays)!=attempts-1 or any(delay<0 for delay in delays):
            raise ValueError('invalid database connection retry policy')
        self.connect,self.attempts,self.delays = connect,attempts,delays
        self.sleep,self.output = sleep if sleep is not None else time.sleep,output
        self.last_attempts = 0

    def __call__(self, **kwargs):
        for number in range(1,self.attempts+1):
            self.last_attempts = number
            try:
                connection = self.connect(**kwargs)
            except Exception as exc:
                # Import lazily so download-only and offline file tools have no
                # database-driver requirement. Authentication/SQL errors aren't retries.
                from psycopg.errors import ConnectionTimeout
                if not isinstance(exc,ConnectionTimeout):
                    raise
                if number==self.attempts:
                    raise DatabaseConnectionTimeout(
                        f'本机数据库连接连续 {self.attempts} 次超时，本次已停止。'
                        '请检查 PostgreSQL 是否就绪及本机连接；稍后用同一任务重试。'
                        '此重试只尝试建立连接，不会重放 SQL 或事务提交。') from exc
                delay = self.delays[number-1]
                self.output(f'[数据库连接] 第 {number}/{self.attempts} 次连接超时，'
                            f'{delay} 秒后重试（下一次 {number+1}/{self.attempts}）。')
                self.sleep(delay)
                continue
            if number>1:
                self.output(f'[数据库连接] 第 {number}/{self.attempts} 次连接成功。')
            return connection


def check_database(connect):
    """Check real authentication and a read-only query; close before downloading."""
    with connect(options='-c default_transaction_read_only=on -c statement_timeout=5000',
                 application_name='collector_pre_download_check') as conn:
        if conn.execute('SELECT 1').fetchone()!=(1,):
            raise RuntimeError('数据库连接检查返回异常结果，尚未开始下载。')
    return dict(passed=True,connection_attempts=getattr(connect,'last_attempts',1),read_only=True)
