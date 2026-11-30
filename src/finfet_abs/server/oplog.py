"""画面の操作の記録（2026-11-30）。

変更を伴う API の要求（POST・PUT・DELETE）のうち、利用者の操作にあたるものを、操作の名前と結果で INFO に記録します。
入力のたびに呼ぶ要求（保存するパスの確認・候補の取得など）は、記録しません（DEBUG のアクセスの記録には出ます）。
パスだけを使い、クエリと本文は記録しません（3.6.2 の 6）。
"""

from __future__ import annotations

import re

#: (メソッド, パスの正規表現, 操作の名前)。名前の {1} などは、正規表現のグループに置き換えます
_OPS: list[tuple[str, re.Pattern, str]] = [(m, re.compile(p), n) for m, p, n in [
    ("POST", r"/api/v1/jobs", "ジョブの作成"),
    ("POST", r"/api/v1/jobs/actions/rearchive", "Archive 層に戻す"),
    ("POST", r"/api/v1/jobs/actions/rearchive-preview", "Archive 層に戻す（対象の確認）"),
    ("POST", r"/api/v1/jobs/actions/([\w-]+)", "ジョブの一括の操作（{1}）"),
    ("PUT", r"/api/v1/jobs/queue-order", "キューの並べ替え"),
    ("PUT", r"/api/v1/jobs/bandwidth", "帯域の上限の変更"),
    ("POST", r"/api/v1/jobs/([^/]+)/actions/([\w-]+)", "ジョブの操作（{2}。ジョブ {1}）"),
    ("POST", r"/api/v1/jobs/([^/]+)/items/actions/([\w-]+)", "Blob の操作（{2}。ジョブ {1}）"),
    ("POST", r"/api/v1/jobs/([^/]+)/items/(\d+)/actions/([\w-]+)", "Blob の操作（{3}。ジョブ {1}・Blob {2}）"),
    ("POST", r"/api/v1/searches", "検索の開始"),
    ("POST", r"/api/v1/searches/([^/]+)/cancel", "検索の中止（検索 {1}）"),
    ("POST", r"/api/v1/searches/([^/]+)/listing-store", "一覧を保存するかの選択（検索 {1}）"),
    ("POST", r"/api/v1/listing/store/clear", "保存した一覧の削除"),
    ("POST", r"/api/v1/searches/([^/]+)/targets/(\d+)/(retry|skip)", "検索の接続先の操作（{3}。検索 {1}・接続先 {2}）"),
    ("POST", r"/api/v1/pattern/infer", "パスパターンの自動生成の開始"),
    ("POST", r"/api/v1/pattern/infer/([^/]+)/cancel", "パスパターンの自動生成の中止"),
    ("POST", r"/api/v1/pattern/infer/([^/]+)/decide", "パスパターンの自動生成の続行の選択"),
    ("POST", r"/api/v1/known-formats/([\w-]+)/build", "既知の形式から作成（{1}）"),
    ("PUT", r"/api/v1/settings", "設定の保存"),
    ("POST", r"/api/v1/settings/reset", "設定を既定に戻す"),
    ("POST", r"/api/v1/settings/proxy/test", "プロキシの接続テスト"),
    ("POST", r"/api/v1/update/check", "更新の確認"),
    ("POST", r"/api/v1/targets/add", "接続先の追加"),
    ("POST", r"/api/v1/targets/test", "接続先の接続テスト"),
    ("POST", r"/api/v1/credentials/delete", "認証情報の削除"),
    ("DELETE", r"/api/v1/credentials/([^/]+)", "認証情報の削除"),
    ("POST", r"/api/v1/credentials/([^/]+)/test", "認証情報の接続テスト"),
    ("POST", r"/api/v1/auth/user/sign-in", "サインイン"),
    ("POST", r"/api/v1/auth/tenants/([^/]+)/sign-in", "テナントへのサインイン"),
    ("POST", r"/api/v1/auth/sign-in/cancel", "サインインの中止"),
    ("POST", r"/api/v1/auth/sign-out", "サインアウト"),
    ("POST", r"/api/v1/auth/default", "既定のアカウントの変更"),
    ("POST", r"/api/v1/history/delete", "検索履歴の削除"),
    ("DELETE", r"/api/v1/history/([^/]+)", "検索履歴の削除"),
    ("POST", r"/api/v1/history/export", "検索履歴のエクスポート"),
    ("POST", r"/api/v1/history/import/commit", "検索履歴のインポート"),
    ("POST", r"/api/v1/fs/mkdir", "フォルダーの作成"),
    ("POST", r"/api/v1/fs/open-folder", "フォルダーを開く"),
    ("POST", r"/api/v1/app/shutdown", "本ツールの終了"),
    ("POST", r"/api/v1/tutorial/launch", "チュートリアルの開始"),
]]


def operation(method: str, path: str) -> str | None:
    """利用者の操作にあたる要求なら、操作の名前を返します。"""
    for m, rx, name in _OPS:
        if m != method:
            continue
        mt = rx.fullmatch(path)
        if mt:
            return re.sub(r"\{(\d)\}", lambda x: mt.group(int(x.group(1))) or "", name)
    return None
