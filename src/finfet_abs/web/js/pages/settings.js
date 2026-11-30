// 設定のページ（4.9）。

import * as api from '../api.js';
import { button, clear, h, linkButton, removeButton } from '../dom.js';
import { dateShort, mbps, num, size } from '../format.js';
import { confirmDialog } from '../parts/dialog.js';
import { pickFolder } from '../parts/folder.js';
import { hint } from '../parts/hint.js';
import { checkbox, focusFirstError, formGrid, row, select, setError, showRow, textInput } from '../parts/form.js';
import { toast, toastError } from '../parts/toast.js';
import { chime, SOUND_TYPES } from '../parts/attention.js';
import { runTask } from '../task.js';

const TZ = [['local', 'ローカル時刻'], ['utc', 'UTC']];

/** 各項目の説明（v1.5.0。[?] で表示します。範囲・既定値は、スキーマから加えます）。 */
const HELP = {
  'search.max_results': '1 回の検索で保持する Blob の件数の上限です。上限に達した場合は、検索を打ち切ります。条件を絞り込めない大規模な検索で、メモリと処理時間を消費しすぎないようにするための設定です。',
  'search.max_prefixes': 'パスパターンから作成する prefix（一覧を取得する範囲）の数の上限です。多くするほど取得する Blob が減り処理は速くなりますが、要求の回数が増えます。上限を超えた場合は、より短い prefix にまとめます。',
  'search.merge_trial_pages': '短い prefix でまとめて一覧を取得した方が速いかを試行するページ数です。通常は変更する必要はありません。',
  'search.page_size': '検索とパスパターンの自動生成で、Blob の一覧を 1 回の要求で取得する件数です。Azure の上限が 5,000 件のため、これより大きな値は指定できません。小さくすると、要求の回数が増えて時間がかかりますが、1 回の応答が速く返るため、進捗がこまめに表示されます。通常は 5,000 のままにしてください。合計の件数の上限は「上限件数」で指定します。',
  'search.list_concurrency': '一覧の取得を同時に実行する数です。増やすと処理は速くなりますが、Azure の要求数の制限（スロットリング）を受けやすくなります。',
  'search.input_timezone': '検索ページで日時を入力する際の、既定の基準です。多くのログでは、パス上の日時が UTC です。',
  'search.exclude_adls_directories': 'Data Lake Storage（階層型の名前空間）のディレクトリは、一覧では Blob として表示されます。有効にすると、ディレクトリを検索結果から除外します。',
  'search.keep_recent': '新しいものから順に保持する検索結果の数です。古い結果は自動で削除します（検索履歴の条件は残ります）。',
  'fetch.directory': 'ダウンロードしたファイルを保存するフォルダーの既定値です。ジョブの作成時に変更できます。%USERPROFILE% のような環境変数を使用できます。',
  'fetch.job_folder': '有効にすると、保存先の下にジョブ名のフォルダーを作成して保存します。ジョブごとにファイルを分けて管理できます。',
  'fetch.path_structure': '保存するファイルの名前の付け方です。「階層を保つ」では、Blob 名の「/」をフォルダーの区切りとして扱います。「階層を名前にする」では、「/」を「_」に置き換えて 1 つのフォルダーに保存します。',
  'fetch.conflict': '保存先のフォルダーに、同じ名前のファイルがすでにある場合の扱いです。1 つのジョブの Blob どうしで保存するパスが重なる場合は、ジョブの作成のときに解決の方法を選びます。',
  'fetch.set_mtime': '保存したファイルの更新日時を、Blob の最終更新日時に合わせます。',
  'fetch.verify_md5': 'Blob に Content-MD5 が設定されている場合は、ダウンロードした内容と照合します。一致しない場合は、エラーにします。',
  'fetch.extract_archives': 'ダウンロードした圧縮ファイルを展開します。展開に失敗した場合も、ダウンロードは完了として扱います。',
  'fetch.extract_max_gib': '1 つの圧縮ファイルを展開したときの合計サイズの上限です。上限を超えた場合は、展開を中止します。展開後のサイズが極端に大きくなるファイルへの対策です。',
  'fetch.reuse_search_info_minutes': '検索後、この時間以内にジョブを作成した場合は、Blob の状態の確認を省略し、検索結果の情報を使用します。0 にすると、毎回確認します。',
  'queue.resume_on_startup': '本ツールの終了時に実行中だったジョブを、次回の起動時に自動で再開します。',
  'rehydrate.target_tier': 'Archive の Blob をリハイドレートするときの、復元先の層の既定です。',
  'rehydrate.priority': 'リハイドレートの優先度の既定値です。「高」は短時間（多くの場合 1 時間以内）で完了しますが、料金が高くなります。「標準」は完了まで最大で 15 時間程度かかります。',
  'rehydrate.poll_first_minutes.high': 'リハイドレートの完了を確認する間隔です。最初の確認までの時間と、その後の間隔を指定します。',
  'rehydrate.poll_first_minutes.standard': 'リハイドレートの完了を確認する間隔です。最初の確認までの時間と、その後の間隔を指定します。',
  'rehydrate.check_on_startup': '起動時に、リハイドレートの完了を待っているジョブの状態を確認します。',
  'queue.concurrent_jobs': '同時に実行するジョブの数です。1 にすると、キューの順に 1 件ずつ実行します。',
  'transfer.max_connections': '本ツール全体で、Azure に同時に接続する数の上限です。',
  'transfer.check_concurrency': 'Blob の状態の確認を同時に実行する数です。',
  'transfer.rehydrate_concurrency': 'リハイドレートの要求を同時に送信する数です。',
  'transfer.download_concurrency': '同時にダウンロードする Blob の数です。',
  'transfer.connections_per_blob': 'サイズの大きな Blob を、分割して並行にダウンロードする際の接続数です。',
  'transfer.chunk_size_mib': '1 回の要求でダウンロードするサイズです。回線が不安定な場合は、小さくすると再試行する量を減らせます。',
  'transfer.bandwidth_mbps': 'ダウンロード速度の上限です。0 の場合は無制限です。実行中のジョブにも直ちに反映されます。',
  'transfer.request_rate': '1 秒あたりに Azure に送る要求の数の上限です。',
  'transfer.retry_total': '一時的な失敗（通信の切断、スロットリングなど）が発生した場合に、再試行する回数です。',
  'transfer.connect_timeout': '接続と読み取りの待ち時間です。この時間を超えた場合は、失敗として再試行します。',
  'load.process_priority': '本ツールの処理の優先度（Windows のプロセスの優先度）です。低くすると、ほかの作業への影響を抑えられます。',
  'load.prevent_sleep_downloading': 'ジョブの実行中に、PC がスリープ状態にならないようにします。',
  'auth.default_entra_mode': '接続先の追加で、サインイン中のアカウントから選択する場合の既定の認証方式です。',
  'auth.default_tenant': 'サインインするテナントの既定値です。organizations を指定すると、サインインしたアカウントが所属するテナントを使用します。',
  'auth.client_id': 'サインインに使用するアプリケーション（クライアント）の ID です。組織で指定されている場合のみ変更してください。',
  'auth.sas_expiry_warn_hours': 'SAS の有効期限までの残り時間がこの時間を下回った場合に、警告を表示します。',
  'network.proxy.mode': '「自動」では、Windows のプロキシの設定（環境変数・システムの設定）を使用します。',
  'network.proxy.url': 'プロキシの URL です（例: http://proxy.example:8080）。',
  'network.proxy.bypass': 'プロキシを経由しない宛先です。複数指定する場合は「,」で区切ります。',
  'network.ca_bundle': '組織のプロキシが通信を検査する場合などに、追加で信頼する CA 証明書（PEM 形式）のファイルです。',
  'ui.theme': '画面の色の組み合わせです。',
  'ui.font_size': '画面の文字サイズです。「大」では、表の行やボタンも大きくなります。「画面の大きさに合わせる」では、ブラウザの幅が 1,600px 未満の場合は標準、1,600px 以上の場合は大、2,200px 以上の場合はさらに大きくします（幅の狭い画面の表示は変わりません）。',
  'ui.start_page': '本ツールの起動時に最初に開くページです。',
  'ui.activity_popups': 'お知らせを、画面の右上にポップアップでも表示します。クリックすると、ジョブや検索結果の詳細（エラーの場合はエラーの内容）を開きます。マウスポインターを重ねている間は表示が消えません。表示中のページに関するお知らせは、ポップアップで表示しません。すべてのお知らせは、上部のバーの「お知らせ」から後で確認できます。',
  'ui.sound': 'ジョブの完了・一部失敗・エラー、ダウンロードの開始待ち、サインインが必要になったときに、短い通知音を鳴らします。本ツールの画面を一度も操作していない（クリックしていない）場合は、ブラウザの制限で鳴らないことがあります。',
  'ui.sound_type': '通知音の音色です。ジョブの完了と、エラー・ダウンロードの開始待ち・サインインが必要な場合とで、異なる音を鳴らします。[完了の音を再生]・[エラーの音を再生] で、保存する前に音を確認できます。音の大きさは、Windows とブラウザの音量に従います。',
  'ui.sound_when': '「本ツールの画面がアクティブでない場合のみ」では、ほかのウィンドウやタブを使っている場合にのみ通知音を鳴らします。本ツールの画面を見ている場合は鳴らしません。',
  'ui.browser_notifications_when': '「本ツールの画面がアクティブでない場合のみ」では、ほかのウィンドウやタブを使っている場合にのみ Windows の通知を出します。「常に」では、本ツールの画面を見ている場合も通知を出します。',
  'ui.browser_notifications': 'お知らせを、Windows の通知（ブラウザの通知）でも知らせます。通知を出す場合は、「Windows の通知を出す場合」で選択します。オンにして保存すると、ブラウザが通知の許可を確認します。通知をクリックすると、ジョブなどの詳細を開きます。',
  'ui.taskbar_flash': '本ツールの画面がアクティブでないときに、ジョブの完了・一部失敗・エラーなどで、本ツールの画面のブラウザのウィンドウのタスクバーのアイコンを点滅させます（そのウィンドウを前面にすると止まります）。ブラウザのウィンドウで、本ツールのタブを表示している場合に点滅します。前面のウィンドウは Windows が点滅させないため、本ツールの画面がアクティブな場合は点滅しません。タブのタイトルにも「●」を付けます。',
  'ui.blob_name_display': '検索結果などでの、Blob 名の表示方法の既定値です。',
  'exit.when_closed': '本ツールの画面をすべて閉じた場合に、本ツールを終了します。',
  'update.check_on_startup': '起動時に、GitHub（api.github.com）に問い合わせて、新しい版が公開されていないかを確認します。新しい版がある場合は、お知らせとポップアップで知らせます。GitHub に接続できない場合（インターネットに接続できない環境や、組織のネットワークの制限など）は、何も表示しません。送るのは版の問い合わせだけで、検索の条件・接続先・設定などは送りません。オフにすると、起動時に GitHub へ接続しません（[更新を確認] を押したときだけ確認します）。',
  'exit.wait_seconds': '画面をすべて閉じてから、本ツールが終了するまでの時間です（5 秒以上）。ページの再読み込みなどで、画面が一時的に閉じても終了しないよう、数秒の余裕を持たせています。',
  'log.level': 'ファイル（データ保存先の logs フォルダーの app-日付.log）に出力するログの詳細度です。INFO では、画面の操作（ジョブの作成・設定の保存など）と、受け付けなかった要求の理由を記録します。DEBUG では、さらに、押したボタン・開いたダイアログ・ページの移動などの画面の操作も記録します。問題を調査する場合は DEBUG にしてください。コンソールに表示するログは、「コンソールのログのレベル」で決まります。',
  'log.max_files': 'ログファイルを保持する日数です。古いものから削除します。',
  'log.console': '本ツールの起動時に開くウィンドウ（コンソール）に、ログを表示します。ファイルのログと同様に、秘密の値は伏せ字にします。表示が追いつかない場合は、一部の行を省略します（ファイルにはすべて記録されます）。',
  'log.console_level': 'コンソールに表示するログの詳細度です。ファイルに出力するログのレベルとは別に設定できます。',
  'listing.reuse': '検索とパスパターンの自動生成で取得した Blob の一覧を、メモリ上に一定時間保持します。次の検索では保持した範囲を再利用し、保持していない範囲のみを Azure から取得するため、検索時間を短縮できます。保持した一覧はディスクには保存せず、本ツールの終了時に破棄します。ただし、保持している間に追加・変更された Blob は検索結果に反映されません。最新の状態で検索する場合は、検索ページの [最新の情報に更新] を使用してください。',
  'listing.ttl_minutes': '取得した一覧を保持する時間です。この時間を過ぎた一覧は破棄し、次の検索で再取得します。',
  'listing.max_items': '保持する一覧の合計件数の上限です。上限を超える場合は、古い一覧から破棄します。1 件あたり数百バイトのメモリを使用します。',
  'listing.store': '期間が終わった範囲の Blob の一覧を、データ保存先（listings.db）に保存し、次からの検索で使います。保存した範囲は Azure から取得しないため、検索が速くなります。期間が終わったかは、パスパターンの日時で判断します。保存するのは Blob 名・サイズ・層などで、SAS などの秘密は保存しません。保存の後に追加・変更された Blob は、検索結果の [最新の情報で検索し直す] を使うまで反映されません。「確認する」では、保存できる範囲がある検索が初めて終わったときに、検索結果の画面で確認し、選んだ内容をこの設定にします。「一覧の保持」が無効の場合は、使いません。',
  'listing.store_margin_hours': 'パスの日時の期間が終わってから、この時間を過ぎた範囲だけを保存します（遅れて書き込まれる Blob を取りこぼさないため）。タイムゾーンの違いとして、さらに 14 時間を見込みます。期間が終わった後も書き込まれる形式（コストのエクスポートなど）では、長めにしてください。',
  'listing.store_tier_days': '保存してからこの日数を過ぎた一覧を使った検索では、検索結果に「層が変わっている可能性があります」と表示します。',
  'listing.store_max_mb': '保存した一覧の容量の上限です。上限を超える場合は、最後に使った日時が古い範囲から削除します。',
  'holidays.extra': '日時の変数で祝日を除外する場合などに、祝日として扱う日（会社の休日など）です。YYYY-MM-DD の形式で、複数指定する場合は「,」で区切ります。',
  'holidays.not_holiday': '日本の祝日のうち、祝日として扱わない日（出勤日とする祝日など）です。YYYY-MM-DD の形式で、複数指定する場合は「,」で区切ります。',
  'history.max_entries': '検索履歴を保持する数の上限です。ピン留めした履歴は削除しません。',
};

/**
 * 節の定義。項目は [キー, ラベル, 種類, 追加の指定]。
 * 種類: num（数値）、check（チェックボックス）、select、text、dir（フォルダー）、radios、password
 *
 * 節は、項目の内容で分けます（v1.8.7。依頼 2026-11-29（9））。よく変更する節（画面・通知・検索・ダウンロード）を先に、
 * 通常は変更しない節（速度と負荷・Blob の一覧の取得）を後に置きます。
 */
function sections() {
  return [
    {
      id: 'ui', title: '画面', items: [
        ['ui.theme', 'テーマ', 'radios', { options: [['dark', 'ダーク'], ['light', 'ライト'], ['system', 'Windows の設定に合わせる']] }],
        ['ui.font_size', '文字サイズ', 'radios', { options: [['auto', '画面の大きさに合わせる'], ['normal', '標準'], ['large', '大']] }],
        ['ui.start_page', '起動時に開くページ', 'select', { options: [['jobs', 'ジョブ'], ['search', '検索']] }],
        ['ui.blob_name_display', 'Blob 名の表示', 'select', { options: [['full', '全体'], ['common', '共通する階層を省略'], ['tail', '末尾のみ']] }],
      ],
    },
    {
      id: 'notify', title: '通知', items: [
        ['ui.activity_popups', 'ポップアップ', 'check', { text: 'ジョブの開始・完了・エラー、検索の終了などを、画面の右上にポップアップで通知する' }],
        ['ui.sound', '通知音', 'check', { text: 'ジョブの完了・エラー、ダウンロードの開始待ちなどで、通知音を鳴らす' }],
        ['ui.sound_type', '通知音の種類', 'sound', { options: SOUND_TYPES }],
        ['ui.sound_when', '通知音を鳴らす場合', 'select', { options: [['always', '常に'], ['away', '本ツールの画面がアクティブでない場合のみ']] }],
        ['ui.browser_notifications', 'Windows の通知', 'check', { text: 'お知らせを Windows の通知（ブラウザの通知）でも知らせる' }],
        ['ui.browser_notifications_when', 'Windows の通知を出す場合', 'select', { options: [['away', '本ツールの画面がアクティブでない場合のみ'], ['always', '常に']] }],
        ['ui.taskbar_flash', 'タスクバーの点滅', 'check', { text: '本ツールの画面がアクティブでないときに、ジョブの完了・エラーなどで、ブラウザのタスクバーのアイコンを点滅させる' }],
      ],
    },
    {
      id: 'search', title: '検索', items: [
        ['search.input_timezone', '期間の入力の既定', 'select', { options: TZ }],
        ['holidays.extra', '祝日として扱う日', 'text', { width: 'w-mid', placeholder: '例: 2026-12-29, 2026-12-30', optional: true }],
        ['holidays.not_holiday', '祝日として扱わない日', 'text', { width: 'w-mid', placeholder: '例: 2026-11-23', optional: true }],
        ['search.exclude_adls_directories', 'Data Lake のディレクトリを除外する', 'check'],
        ['search.max_results', '上限件数', 'num', { unit: '件' }],
        ['search.keep_recent', '検索結果を保持する数', 'num', { unit: '件' }],
        ['history.max_entries', '検索履歴の上限', 'num', { unit: '件' }],
      ],
    },
    {
      id: 'download', title: 'ダウンロード', items: [
        ['fetch.directory', '保存先', 'dir'],
        ['fetch.job_folder', 'ジョブのフォルダー', 'check', { text: '保存先の下にジョブごとのフォルダーを作成する' }],
        ['fetch.path_structure', 'パス構造', 'select', { options: [['preserve', '階層を保つ'], ['flatten', '階層を名前にする'], ['name_only', 'ファイル名のみ'], ['template', '指定する']] }],
        ['fetch.conflict', '保存先にある同名のファイル', 'select', { options: [['number', '番号を付ける'], ['skip', 'スキップ'], ['overwrite', '上書き']] }],
        ['fetch.set_mtime', '最終更新日時', 'check', { text: 'ファイルの更新日時を Blob の最終更新日時にする' }],
        ['fetch.verify_md5', 'MD5 の照合', 'check', { text: 'Content-MD5 が設定されている Blob を、ダウンロード後に照合する' }],
        ['fetch.extract_archives', '圧縮ファイルの展開', 'check', { text: 'ダウンロードした圧縮ファイル（zip・tar・gz・bz2・xz）を、同じフォルダーに展開する（.tar.gz のような多重の圧縮もすべて展開し、元のファイルは残す）' }],
        ['fetch.extract_max_gib', '展開の上限', 'num', { unit: 'GiB（1 つの圧縮ファイルを展開したときの合計サイズ。超えた場合は展開を中止）' }],
      ],
    },
    {
      id: 'job', title: 'ジョブ', items: [
        ['queue.concurrent_jobs', '同時に実行するジョブの数', 'num'],
        ['fetch.reuse_search_info_minutes', '検索結果を確認の代わりに使用する時間', 'num', { unit: '分' }],
        ['queue.resume_on_startup', '起動時に実行中だったジョブを再開する', 'check'],
        [['load.prevent_sleep_downloading', 'load.prevent_sleep_waiting'], 'スリープの抑止', 'sleep'],
      ],
    },
    {
      id: 'rehydrate', title: 'リハイドレート', items: [
        ['rehydrate.target_tier', '復元先の層', 'select', { options: [['Hot', 'Hot'], ['Cool', 'Cool'], ['Cold', 'Cold']] }],
        ['rehydrate.priority', '優先度', 'select', { options: [['Standard', '標準'], ['High', '高']] }],
        [['rehydrate.poll_first_minutes.high', 'rehydrate.poll_interval_minutes.high'], '完了の確認の間隔（高）', 'poll'],
        [['rehydrate.poll_first_minutes.standard', 'rehydrate.poll_interval_minutes.standard'], '完了の確認の間隔（標準）', 'poll'],
        ['rehydrate.check_on_startup', '起動時にリハイドレート待ちのジョブを確認する', 'check'],
      ],
    },
    {
      id: 'auth', title: '認証', items: [
        ['auth.default_entra_mode', '既定の Entra ID の方式', 'radios', { options: [['user_account', 'Entra ID ユーザーアカウント'], ['access_key', 'アクセスキー']] }],
        ['auth.default_tenant', '既定のテナント', 'text', { width: 'w-mid', placeholder: 'organizations' }],
        ['auth.client_id', 'クライアント ID', 'text', { width: 'w-mid', mono: true, resetDefault: true }],
        ['auth.sas_expiry_warn_hours', 'SAS の期限の警告', 'num', { unit: '時間前' }],
      ],
    },
    {
      // 節の ID は、以前の「プロキシ」の節と同じ proxy のままにします（/settings#proxy で開けるように）
      id: 'proxy', title: 'ネットワーク', items: [
        ['network.proxy.mode', 'プロキシ', 'radios', { options: [['auto', '自動'], ['manual', '指定する'], ['none', '使わない']] }],
        ['network.proxy.url', 'プロキシの URL', 'text', { width: 'w-long', mono: true, placeholder: 'http://proxy.example:8080', when: 'manual' }],
        ['network.proxy.bypass', '使わない宛先', 'text', { width: 'w-long', mono: true, placeholder: '*.contoso.com, 10.0.0.0/8', when: 'manual', optional: true }],
        ['network.proxy.username', 'ID', 'text', { width: 'w-mid', when: 'manual', optional: true }],
        ['network.proxy.password', 'パスワード', 'password', { width: 'w-mid', when: 'manual', optional: true }],
        ['network.ca_bundle', '追加の CA 証明書', 'text', { width: 'w-long', mono: true, placeholder: 'C:\\certs\\contoso-ca.pem', optional: true }],
        ['__proxy_test', '', 'proxytest'],
        ['transfer.retry_total', '再試行の回数', 'num', { unit: '回' }],
        [['transfer.connect_timeout', 'transfer.read_timeout'], 'タイムアウト', 'timeouts'],
      ],
    },
    {
      id: 'load', title: '速度と負荷', items: [
        ['transfer.bandwidth_mbps', '帯域の上限', 'num', { unit: 'MB/s', mbps: true, step: 'any' }],
        ['transfer.max_connections', '全体の同時接続数', 'num'],
        ['transfer.download_concurrency', 'ダウンロードの同時実行数', 'num', { unit: 'Blob' }],
        ['transfer.connections_per_blob', '1 Blob あたりの接続数', 'num'],
        ['transfer.chunk_size_mib', 'チャンクサイズ', 'num', { unit: 'MiB' }],
        ['transfer.check_concurrency', '状態確認の並列数', 'num'],
        ['transfer.rehydrate_concurrency', 'リハイドレートの要求の並列数', 'num'],
        ['transfer.request_rate', '要求の数の上限', 'num', { unit: '件/秒' }],
        ['load.process_priority', '処理の優先度', 'select', { options: [['normal', '通常'], ['below_normal', 'やや低い'], ['background', '低い（バックグラウンド）']] }],
      ],
    },
    {
      id: 'listing', title: 'Blob の一覧の取得', items: [
        ['search.page_size', '1 回の要求で取得する件数', 'num', { unit: '件' }],
        ['search.list_concurrency', '一覧の取得の並列数', 'num'],
        ['search.max_prefixes', 'prefix の上限', 'num'],
        ['search.merge_trial_pages', 'まとめて取得を試行するページ数', 'num'],
        ['listing.reuse', '一覧の保持', 'check', { text: '取得した Blob の一覧を一定時間保持し、次の検索で再利用する' }],
        ['listing.ttl_minutes', '一覧を保持する時間', 'num', { unit: '分' }],
        ['listing.max_items', '保持する一覧の上限', 'num', { unit: '件' }],
        ['listing.store', '一覧の保存', 'select', { options: [['ask', '確認する'], ['save', '保存して使う'], ['off', '保存しない']] }],
        ['listing.store_margin_hours', '保存する範囲の余裕', 'num', { unit: '時間（期間が終わってから）' }],
        ['listing.store_tier_days', '層の注意を表示する日数', 'num', { unit: '日' }],
        ['listing.store_max_mb', '保存する容量の上限', 'num', { unit: 'MB' }],
        ['__liststore', '保存した一覧', 'liststore'],
      ],
    },
    {
      id: 'startup', title: '起動と終了', items: [
        ['exit.when_closed', '自動の終了', 'check', { text: '本ツールの画面（ブラウザのタブ）をすべて閉じた場合に、本ツールを終了する（実行中のジョブ・検索がある場合は、完了後に終了します）' }],
        ['exit.wait_seconds', '終了までの時間', 'num', { unit: '秒（画面をすべて閉じてから）' }],
        ['__other_browser', '別のブラウザで開く', 'other_browser'],
        ['update.check_on_startup', '更新の確認', 'check', { text: '起動時に、新しい版が公開されていないかを GitHub で確認する' }],
        ['__update', '新しい版', 'update'],
      ],
    },
    {
      id: 'help', title: 'ヘルプ', items: [
        ['__tutorial', 'チュートリアル', 'tutorial'],
        ['__docs', 'ドキュメント', 'docs'],
      ],
    },
    {
      id: 'data', title: 'データとログ', items: [
        ['__data_dir', 'データ保存先', 'datadir'],
        ['log.level', 'ログのレベル', 'select', { options: [['DEBUG', 'DEBUG'], ['INFO', 'INFO'], ['WARNING', 'WARNING'], ['ERROR', 'ERROR']] }],
        ['log.max_files', 'ログを保存する数', 'num', { unit: '日分' }],
        ['log.console', 'コンソールの表示', 'check', { text: '本ツールを起動したウィンドウ（コンソール）にもログを表示する' }],
        ['log.console_level', 'コンソールのログのレベル', 'select', { options: [['DEBUG', 'DEBUG'], ['INFO', 'INFO'], ['WARNING', 'WARNING'], ['ERROR', 'ERROR']] }],
        ['__reset', '設定の初期化', 'reset'],
      ],
    },
  ];
}

export async function render(ctx) {
  const { root } = ctx;
  const res = await api.get('/api/v1/settings');
  const schema = Object.fromEntries(res.schema.map((s) => [s.key, s]));
  let saved = res.values;
  const session = api.session;
  /** @type {Map<string, {get: () => any, set: (v: any) => void, el: HTMLElement}>} */
  const fields = new Map();
  const whenRows = [];
  const bar = h('div', { class: 'sticky-bottom', hidden: true },
    button('保存', () => save(), { primary: true }),
    removeButton('変更を破棄', () => { load(saved); updateDirty(); }));

  const changes = () => {
    const out = {};
    for (const [key, f] of fields) {
      const v = f.get();
      if (key === 'network.proxy.password') {
        if (v !== '') out[key] = v;
        continue;
      }
      if (JSON.stringify(v) !== JSON.stringify(saved[key])) out[key] = v;
    }
    return out;
  };
  const updateDirty = () => { bar.hidden = Object.keys(changes()).length === 0; };
  const updateWhen = () => {
    const mode = fields.get('network.proxy.mode')?.get();
    for (const [nodes, when] of whenRows) showRow(nodes, mode === when);
  };

  const validateNum = (key, input) => {
    const s = schema[key];
    const v = input.value.trim();
    let msg = null;
    if (v === '' || Number.isNaN(Number(v))) msg = '数値を入力してください。';
    else if (s.kind === 'int' && !/^-?\d+$/.test(v)) msg = '整数を入力してください。';
    else if ((s.min !== undefined && Number(v) < s.min) || (s.max !== undefined && Number(v) > s.max)) msg = `${Number(s.min).toLocaleString('en-US')}〜${Number(s.max).toLocaleString('en-US')} の範囲で入力してください。`;
    setError(input, msg);
    return !msg;
  };

  const numInput = (key, opt = {}) => {
    const input = textInput('', { width: 'w-num', inputmode: 'decimal', 'aria-label': opt.label, onblur: () => validateNum(key, input), oninput: () => { updateDirty(); if (opt.after) opt.after(); } });
    input.classList.add('num');
    fields.set(key, { el: input, get: () => (schema[key].kind === 'float' ? Number(input.value) : (/^-?\d+$/.test(input.value.trim()) ? Number(input.value) : input.value)), set: (v) => { input.value = String(v); } });
    return input;
  };
  const checkField = (key, text) => {
    const lab = checkbox(text, false, () => updateDirty());
    const input = lab.querySelector('input');
    fields.set(key, { el: input, get: () => input.checked, set: (v) => { input.checked = Boolean(v); } });
    return lab;
  };

  const buildItem = (item) => {
    const [key, label, kind, opt = {}] = item;
    switch (kind) {
      case 'num': {
        const input = numInput(key, { label });
        const parts = [input];
        if (opt.unit) parts.push(h('span', { class: 'unit', text: opt.unit }));
        if (opt.mbps) {
          const conv = h('span', { class: 'unit' });
          const upd = () => { conv.textContent = Number(input.value) > 0 ? mbps(input.value) : '0 で無制限'; };
          input.addEventListener('input', upd);
          fields.get(key).after = upd;
          parts.push(conv);
          const f = fields.get(key);
          const origSet = f.set;
          f.set = (v) => { origSet(v); upd(); };
        }
        return row(label, parts, { inline: true });
      }
      case 'check':
        return row(opt.text ? label : '', checkField(key, opt.text || label), { inline: true });
      case 'select': {
        const el = select(opt.options, '', { onchange: () => updateDirty(), 'aria-label': label });
        fields.set(key, { el, get: () => el.value, set: (v) => { el.value = v; } });
        return row(label, el);
      }
      case 'sound': {
        // 通知音の種類（v1.8.7）: 選んだ音を、保存する前に再生して確かめられます
        const el = select(opt.options, '', { onchange: () => updateDirty(), 'aria-label': label });
        fields.set(key, { el, get: () => el.value, set: (v) => { el.value = v; } });
        return row(label, [el, button('完了の音を再生', () => chime('ok', el.value)), button('エラーの音を再生', () => chime('warn', el.value))], { inline: true });
      }
      case 'radios': {
        const wrap = h('div', { class: 'radios', role: 'radiogroup', 'aria-label': label });
        const inputs = opt.options.map(([v, text]) => {
          const input = h('input', { type: 'radio', name: key, value: v, onchange: () => { updateDirty(); updateWhen(); } });
          wrap.appendChild(h('label.check', null, input, text));
          return input;
        });
        fields.set(key, { el: inputs[0], get: () => (inputs.find((i) => i.checked) || {}).value, set: (v) => inputs.forEach((i) => { i.checked = i.value === v; }) });
        return row(label, wrap);
      }
      case 'text':
      case 'password': {
        const input = textInput('', { width: opt.width, mono: opt.mono, placeholder: opt.placeholder, type: kind === 'password' ? 'password' : 'text', oninput: () => updateDirty(), 'aria-label': label });
        fields.set(key, { el: input, get: () => input.value.trim(), set: (v) => { input.value = v ?? ''; } });
        if (kind === 'password') {
          fields.get(key).set = () => { input.value = ''; input.placeholder = saved['network.proxy.password_set'] ? '設定済み（変更する場合のみ入力）' : ''; };
        }
        const parts = [input];
        if (opt.resetDefault) {
          parts.push(linkButton('既定に戻す', () => { input.value = schema[key].default; updateDirty(); }));
        }
        const r = row(label, parts, { inline: true, optional: opt.optional });
        if (opt.when) whenRows.push([r, opt.when]);
        return r;
      }
      case 'dir': {
        const input = textInput('', { width: 'w-mid', 'aria-label': label, oninput: () => updateDirty() });
        fields.set(key, { el: input, get: () => input.value.trim(), set: (v) => { input.value = v; } });
        const pick = button('選択', async () => {
          const r = await pickFolder({ initial: input.value });
          if (r) { input.value = r.path; updateDirty(); }
        });
        return row(label, [input, pick], { inline: true });
      }
      case 'poll': {
        const [k1, k2] = key;
        return row(label, [h('span', { class: 'labeled' }, h('span', { text: '最初は' }), numInput(k1, { label: `${label} 最初` }), h('span', { text: '分後、' })), h('span', { class: 'labeled' }, h('span', { text: '以降は' }), numInput(k2, { label: `${label} 以降` }), h('span', { text: '分ごと' }))], { inline: true });
      }
      case 'timeouts': {
        const [k1, k2] = key;
        return row(label, [h('span', { class: 'labeled' }, h('span', { text: '接続' }), numInput(k1, { label: '接続のタイムアウト' }), h('span', { text: '秒、' })), h('span', { class: 'labeled' }, h('span', { text: '読み取り' }), numInput(k2, { label: '読み取りのタイムアウト' }), h('span', { text: '秒' }))], { inline: true });
      }
      case 'sleep': {
        const [k1, k2] = key;
        return row(label, [checkField(k1, 'ダウンロード中はスリープ状態にしない'), checkField(k2, 'リハイドレート待ちの間もスリープ状態にしない')]);
      }
      case 'proxytest': {
        const out = h('div', { class: 'pre' });
        const btn = button('接続を確認', async () => {
          out.textContent = '確認しています…';
          try {
            const r = await runTask('POST', '/api/v1/settings/proxy/test', {});
            out.textContent = r.results.map((x) => `${x.ok ? 'OK' : 'NG'}  ${x.target}  ${x.via}${x.message ? `  ${x.message}` : ''}`).join('\n');
          } catch (e) {
            out.textContent = e.message;
          }
        });
        return row('', [btn, out]);
      }
      case 'datadir': {
        const parts = [h('div', null, h('span', { class: 'mono', text: res.data_dir }), h('span', { class: 'muted', text: `　${res.mode_label}` })),
          linkButton('フォルダーを開く', () => api.post('/api/v1/fs/open-folder', { path: res.data_dir }).catch((e) => toastError(e)))];
        if (session.acl_warning) parts.push(h('div', { class: 'warn', text: 'データフォルダーのアクセス制限（ACL）を設定できませんでした。ほかのユーザーがデータを閲覧できる可能性があります。' }));
        return row(label, parts);
      }
      case 'liststore': {
        // 保存した一覧（2026-11-30）: 接続先ごとの範囲の数・件数・容量と、削除
        const box = h('div', { class: 'liststore' });
        const draw = async () => {
          clear(box);
          let s;
          try { s = await api.get('/api/v1/listing/store'); } catch (e) { box.append(h('div', { class: 'danger', text: e.message })); return; }
          if (!s.targets.length) { box.append(h('div', { class: 'muted', text: '保存した一覧はありません。' })); return; }
          const del = async (t) => {
            const all = !t;
            const ok = await confirmDialog({ title: all ? '保存した一覧をすべて削除しますか' : '保存した一覧を削除しますか',
              body: all ? '保存したすべての一覧を削除します。次の検索では、Blob の一覧を Azure から取得します。'
                : `${t.storage_account} / ${t.container} の保存した一覧を削除します。次の検索では、Blob の一覧を Azure から取得します。`, okText: '削除' });
            if (!ok) return;
            try {
              const r = await api.post('/api/v1/listing/store/clear', t ? { storage_account: t.storage_account, endpoint_suffix: t.endpoint_suffix, container: t.container } : {});
              toast(`保存した一覧を削除しました（範囲 ${num(r.removed)} 個）`);
            } catch (e) { toastError(e); }
            draw();
          };
          box.append(h('div', { class: 'table-scroll' }, h('table', { class: 'simple-table' },
            h('thead', null, h('tr', null, ...['ストレージアカウント / コンテナー', '範囲', '件数', '容量', '保存した日時', ''].map((x) => h('th', { text: x })))),
            h('tbody', null, s.targets.map((t) => h('tr', null,
              h('td', { text: `${t.storage_account} / ${t.container}` }), h('td', { class: 'num', text: num(t.ranges) }),
              h('td', { class: 'num', text: num(t.items) }), h('td', { class: 'num', text: size(t.bytes) }),
              h('td', { text: t.oldest.slice(0, 10) === t.newest.slice(0, 10) ? dateShort(t.oldest) : `${dateShort(t.oldest)} 〜 ${dateShort(t.newest)}` }),
              h('td', null, removeButton('削除', () => del(t)))))))),
          h('div', { class: 'line' }, h('span', { class: 'muted', text: `合計 ${size(s.bytes)}` }), removeButton('すべて削除', () => del(null))));
        };
        draw();
        return row(label, [box]);
      }
      case 'tutorial':
        // チュートリアル（4.12）: 通常のモードでは、デモモードの本ツールを起動して新しいタブで始めます
        return row(label, [button('チュートリアルを始める', () => import('../parts/tutorial.js').then((t) => t.launch())),
          h('div', { class: 'muted', text: session.demo ? '架空のデータで、検索からダウンロードまでの流れを体験します。'
            : '架空のデータで、検索からダウンロードまでの流れを体験します。デモモードの FinFeT を起動し、新しいタブで開きます（実際の Azure には接続しません）。' })]);
      case 'other_browser':
        // 別のブラウザで開く（v1.7.2）: 起動コード付きの URL（1 回だけ・60 秒間有効）を表示します
        return row(label, [button('URL を表示', () => import('../parts/other-browser.js').then((m) => m.openOtherBrowserDialog())),
          h('div', { class: 'muted', text: 'この画面を、既定のブラウザ以外のブラウザで開くための URL を表示します。' })]);
      case 'update': {
        // 更新の確認（2026-12-01）: いまの版・最新の版と [更新を確認]。お知らせの [開く] は、ここ（#update）を開きます
        const box = h('div', { class: 'update-box', id: 'update' });
        const draw = (st, checking) => {
          clear(box);
          box.append(h('div', { text: `いまの版: v${st.current}` }));
          if (checking) box.append(h('div', { class: 'muted', text: 'GitHub に問い合わせています…' }));
          else if (!st.checked_at) box.append(h('div', { class: 'muted', text: 'まだ確認していません。' }));
          else {
            if (st.newer) {
              box.append(h('div', { class: 'update-new' },
                h('strong', { text: `新しい版 ${st.latest} が公開されています${st.published_at ? `（${dateShort(st.published_at)}）` : ''}。` }), ' ',
                h('a', { href: st.release_url, target: '_blank', rel: 'noopener', text: 'Release ページを開く' }), '　',
                h('a', { href: '/docs/setup.html#update', target: '_blank', rel: 'noopener', text: '更新の手順' })));
            } else if (st.latest) {
              box.append(h('div', { text: `最新の版を使っています（公開されている最新の版: ${st.latest}）。` }));
            }
            if (!st.ok) box.append(h('div', { class: 'danger', text: st.message }));
            box.append(h('div', { class: 'muted', text: `確認した日時: ${dateShort(st.checked_at)}` }));
          }
          box.append(h('div', { class: 'line' }, button('更新を確認', async () => {
            draw(st, true);
            try { draw(await runTask('POST', '/api/v1/update/check', {}), false); } catch (e) { toastError(e); draw(st, false); }
          }, { disabled: checking, title: 'GitHub に問い合わせて、新しい版が公開されていないかを確認します' })));
        };
        api.get('/api/v1/update').then((st) => draw(st, false)).catch((e) => box.append(h('div', { class: 'danger', text: e.message })));
        return row(label, [box]);
      }
      case 'docs':
        return row(label, [button('ドキュメントを開く', () => window.open('/docs/index.html', '_blank', 'noopener')),
          h('div', { class: 'muted', text: '本ツールの使い方やトラブルシューティングのドキュメントを、新しいタブで開きます。' })]);
      case 'reset':
        return row(label, button('設定を既定に戻す', async () => {
          const ok = await confirmDialog({ title: '設定を既定に戻しますか', body: 'すべての設定を既定値に戻します。保存されているプロキシのパスワードも削除されます。', okText: '既定に戻す' });
          if (!ok) return;
          const r = await api.post('/api/v1/settings/reset', {});
          saved = r.values;
          load(saved);
          updateDirty();
          toast('設定を既定に戻しました');
        }));
      default:
        return [];
    }
  };

  // 項目の説明と、範囲・既定値（v1.5.0）
  const fmtNum = (v) => Number(v).toLocaleString('en-US');
  const metaOf = (key, kind, opt) => {
    const s = schema[key];
    if (!s) return '';
    const unit = opt.unit && !opt.unit.includes('（') ? ` ${opt.unit}` : '';
    if (s.kind === 'int' || s.kind === 'float') {
      const zero = opt.mbps ? '（0 で無制限）' : '';
      return `範囲: ${fmtNum(s.min)}〜${fmtNum(s.max)}${unit}${zero}　既定: ${fmtNum(s.default)}${unit}`;
    }
    if (s.kind === 'bool') return `既定: ${s.default ? '有効' : '無効'}`;
    if (opt.options) {
      const o = opt.options.find(([v]) => v === s.default);
      return o ? `既定: ${o[1]}` : '';
    }
    if (s.kind === 'str' && s.default) return `既定: ${s.default}`;
    return '';
  };
  const helpFor = (item) => {
    const [key, label, kind, opt = {}] = item;
    const keys = Array.isArray(key) ? key : [key];
    const text = HELP[keys[0]];
    const metas = keys.map((k, i) => {
      const m = metaOf(k, kind, opt);
      if (!m || keys.length === 1) return m;
      const names = { poll: ['最初', '以降'], timeouts: ['接続（秒）', '読み取り（秒）'], sleep: ['ダウンロード中', 'リハイドレート待ち'] }[kind] || [];
      return `${names[i] || k}: ${m}`;
    }).filter(Boolean);
    if (!text && !metas.length) return null;
    return hint(() => [text ? h('p', { text }) : null, ...metas.map((m) => h('p', { class: 'hint-meta', text: m }))].filter(Boolean), `${label || opt.text || ''} の説明`);
  };
  const buildWithHelp = (item) => {
    const nodes = buildItem(item);
    if (!Array.isArray(nodes) || nodes.length !== 2) return nodes;
    const btn = helpFor(item);
    if (!btn) return nodes;
    const [lab, ctl] = nodes;
    if (lab.textContent.trim()) lab.append(btn);
    else ctl.append(btn);
    return nodes;
  };

  const secs = sections();
  const toc = h('nav', { class: 'settings-toc', 'aria-label': '設定の節' });
  // 幅が狭いときは、左の目次の代わりに、ページの見出しの下に節を横に並べます（v1.7.4）
  const chips = h('nav', { class: 'settings-chips', 'aria-label': '設定の節' });
  const body = h('div', { class: 'settings-body' });
  for (const sec of secs) {
    toc.appendChild(h('a', { href: `#${sec.id}`, dataset: { sec: sec.id } }, sec.title));
    chips.appendChild(h('a', { href: `#${sec.id}`, dataset: { sec: sec.id } }, sec.title));
    body.appendChild(h('section', { id: sec.id }, h('h2', { text: sec.title }), formGrid(...sec.items.map(buildWithHelp))));
  }

  const load = (values) => {
    for (const [key, f] of fields) {
      f.set(values[key]);
      setError(f.el, null);
    }
    updateWhen();
  };

  async function save() {
    let ok = true;
    for (const [key, f] of fields) {
      if (schema[key] && (schema[key].kind === 'int' || schema[key].kind === 'float')) ok = validateNum(key, f.el) && ok;
    }
    if (!ok) {
      focusFirstError(body);
      return;
    }
    const ch = changes();
    try {
      const r = await api.put('/api/v1/settings', { changes: ch });
      saved = r.values;
      load(saved);
      updateDirty();
      if (ch['ui.browser_notifications'] && 'Notification' in window && Notification.permission !== 'granted') {
        // 拒否されている場合は、ブラウザが確認を出さないため、許可の方法を案内します（v1.8.6）
        const r = Notification.permission === 'default' ? await Notification.requestPermission().catch(() => 'default') : Notification.permission;
        if (r === 'denied') toast('ブラウザで、本ツールの通知が許可されていません。アドレスバーの左のアイコンから、通知を許可してください。');
      }
      toast('設定を保存しました');
    } catch (e) {
      if (e.fields) {
        for (const [k, msg] of Object.entries(e.fields)) {
          const f = fields.get(k);
          if (f) setError(f.el, msg);
        }
        focusFirstError(body);
      } else {
        toastError(e);
      }
    }
  }

  // ページの見出しと節の一覧は、スクロールしても上に残します（v1.7.4。依頼者の意見）
  const head = h('div', { class: 'settings-head' }, h('div', { class: 'page-head' }, h('h1', { text: '設定' })), chips);
  root.append(head, h('div', { class: 'settings-layout' }, toc, body), bar);
  // 見出しの高さ（幅で変わります）を、目次の位置と、節へ移ったときの余白に使います
  const headRo = new ResizeObserver(() => root.style.setProperty('--settings-head-h', `${Math.ceil(head.getBoundingClientRect().height)}px`));
  headRo.observe(head);
  load(saved);
  updateDirty();
  ctx.setGuard(() => (Object.keys(changes()).length ? '保存されていない設定の変更があります。' : null));

  // 現在の節を目次で示します。上端を過ぎた最後の節を現在の節とし、最後までスクロールしたら最後の節にします
  // （v1.5.0: 最後の節が短いと、上端まで来ずにハイライトされなかったため）。目次をクリックした節は、次に手で動かすまで保ちます
  const links = new Map([...toc.querySelectorAll('a')].map((a) => [a.dataset.sec, a]));
  const chipLinks = new Map([...chips.querySelectorAll('a')].map((a) => [a.dataset.sec, a]));
  const sectionEls = [...body.querySelectorAll(':scope > section')];
  const scroller = (() => {
    for (let el = body.parentElement; el && el !== document.body; el = el.parentElement) {
      const oy = getComputedStyle(el).overflowY;
      if ((oy === 'auto' || oy === 'scroll') && el.scrollHeight > el.clientHeight) return el;
    }
    return document.scrollingElement || document.documentElement;
  })();
  let pinned = null;
  let shownId = null;
  const setCurrent = (id) => {
    links.forEach((a, k) => a.classList.toggle('current', k === id));
    chipLinks.forEach((a, k) => a.classList.toggle('current', k === id));
    if (id === shownId) return;
    shownId = id;
    // 横に並べた節の一覧では、現在の節が見えるように横にスクロールします（ページは縦に動かしません）
    const a = chipLinks.get(id);
    if (a && chips.scrollWidth > chips.clientWidth) {
      const l = a.offsetLeft - chips.offsetLeft;
      if (l < chips.scrollLeft || l + a.offsetWidth > chips.scrollLeft + chips.clientWidth) chips.scrollLeft = Math.max(0, l - 16);
    }
  };
  const updateCurrent = () => {
    if (pinned) { setCurrent(pinned); return; }
    // 上に残す見出しの下端を、節の上端と比べる位置にします（v1.7.4）
    const top = head.getBoundingClientRect().bottom - 8;
    let cur = sectionEls[0]?.id;
    let curTop = -Infinity;
    for (const s of sectionEls) {
      const t = s.getBoundingClientRect().top - top;
      // 広い画面の 2 列では、同じ行の節は上端が同じため、左（先）の節を優先します
      if (t <= 80 && t > curTop + 1) { cur = s.id; curTop = t; }
    }
    if (scroller.scrollTop + scroller.clientHeight >= scroller.scrollHeight - 4 && scroller.scrollTop > 0) cur = sectionEls[sectionEls.length - 1]?.id;
    setCurrent(cur);
  };
  const scrollTarget = scroller === document.scrollingElement || scroller === document.documentElement ? window : scroller;
  let raf = 0;
  const onScroll = () => { if (!raf) raf = requestAnimationFrame(() => { raf = 0; updateCurrent(); }); };
  const unpin = () => { pinned = null; };
  scrollTarget.addEventListener('scroll', onScroll, { passive: true });
  for (const ev of ['wheel', 'touchstart', 'keydown']) window.addEventListener(ev, unpin, { passive: true });
  for (const nav of [toc, chips]) nav.addEventListener('click', (e) => { const a = e.target.closest('a[data-sec]'); if (a) { pinned = a.dataset.sec; setCurrent(pinned); } });
  ctx.onLeave(() => {
    scrollTarget.removeEventListener('scroll', onScroll);
    headRo.disconnect();
    for (const ev of ['wheel', 'touchstart', 'keydown']) window.removeEventListener(ev, unpin);
  });
  updateCurrent();
  if (ctx.hash) document.getElementById(ctx.hash)?.scrollIntoView();
}
