"""
core/kyoshin_detector.py
========================
強震モニタ（リアルタイム震度画像）の色相解析結果から、
数値APIを使わずに「揺れの検知・広がり・終了」を管理するコアロジック。

【2026-07-23 根本的な設計見直し】
これまで3回にわたり「一度検知すると通知が止まらない」バグが
形を変えて再発した。すべての再発は、観測点ごとに「震度が高いという
理由だけで無条件に"上昇中"とみなす救済ロジック」と「観測点ごとの
複雑な動的延長タイマー」を組み合わせたことに起因していた。
震度が高止まりし続ける限り「上昇中」の判定が真であり続けてしまい、
それを止めるための特例処理（stale判定）をあちこちに追加するたびに、
別の経路で同じ問題が再発するというパッチワークになっていた。

今回、以下の2点を軸に設計をやり直した。

1. 「上昇トリガー」は基準値との差分のみで判定する（震度の絶対値による
   無条件の救済は行わない）。
   基準値は過去10〜25秒の平均であり、震度が一定値のまま推移すれば
   基準値もその値に収束するため、diff は自然にゼロへ近づく。
   つまり「上昇トリガー」は放っておいても自己終息する性質を持つ。
   これにより「ずっと真であり続ける」状態そのものが構造的に
   発生しなくなる。

2. イベントの生死は、観測点ごとの個別タイマーではなく、
   イベント1つにつきたった1つの値 `last_rise_at`
   （そのイベントに属するいずれかの観測点で、最後に本物の上昇が
   確認された時刻）で判定する。
   `now - event.last_rise_at > event_timeout_sec` を満たしたら
   問答無用でイベントを終了する。判定箇所は tick() 内の1箇所のみ。

この2つにより、以前あった以下の概念をすべて削除した:
  - 観測点ごとの動的延長タイマー（expire_at, base_timeout_sec,
    timeout_per_shindo, active_floor_shindo, stale_after_sec）
  - 震度の絶対値による無条件の上昇判定（high_value_bypass_shindo）
  - 大都市圏ごとの個別しきい値（city_group, rise_threshold_overrides。
    実際にはどこからも指定されていなかった死んだ設定だった）

【三段構えの誤検知対策（変更なし）】
A. 時間軸: 過去10〜25秒の震度の平均を基準値とし、
   「現在値 - 基準値」の上昇幅がしきい値を超えたら「上昇トリガー」
B. 空間軸: 上昇トリガーが立った観測点は、あらかじめ静的に持たせた
   近隣観測点リストのうち何点が同時に上昇しているかで real/noise を判定
C. 状態管理: 揺れを検知した観測点群を SeismicEvent としてまとめ、
   別イベントの観測点と隣接したら「より古い(=震源に近い)イベント」へマージ

【ライフサイクル（単純化後）】
- イベント終了条件はただ1つ: 「そのイベントで最後に上昇トリガーが
  立ってから event_timeout_sec 秒が経過した」
- ブラックリスト: 「周囲無反応 + 過去10〜25秒でほぼ変化なし + 現在値が
  異常に高い」観測点は機器異常とみなし、以後の検知対象から除外する

参考: https://qiita.com/ingen084/items/82985e8d3227c97c608d
      （強震モニタの画像から揺れていることを検知する／ingen084氏）

【2026-12-20 追加: 距離重み付けスコアによる空間検証（任意。score_enabled）】
KyoshinEewViewer（ingen084氏、MIT）の ShakeDetectionEngine の考え方を参考に、従来の「近隣K点のうち
N点が同時に上昇」に加えて、次の条件も満たしたときだけ上昇を「本物」とみなす（従来の判定に対して
追加で絞り込む。検知は減る方向にだけ働く）。
  - 近隣（半径 score_max_distance_km 以内、最大 score_max_neighbors 点）を距離で重み付けする。
    近すぎる点（score_peak_distance_km 未満）は、色ノイズが相関しやすく生活振動の影響も受けるため
    重みを下げ、遠すぎる点は相関が下がるため重みを下げる。
  - 上昇している近隣は「重み×(上昇幅 − score_intensity_offset)」を加点し、上昇していない近隣は
    「重み×score_no_change_penalty」を減点する。
  - スコアが「有効な近隣の重み合計 × score_threshold_ratio」以上のときだけ確定する。
  参考元: https://github.com/ingen084/KyoshinEewViewerIngen
          src/KyoshinEewViewer.Core/ShakeDetection/（MIT, Copyright (c) 2019 ingen084。
          全文は THIRD_PARTY_NOTICES.md の 3.5）

【2026-12-20 追加: algorithm="kevi"（KyoshinEewViewer の検知アルゴリズム）】
ingen084氏の記事「強震モニタの画像から揺れていることを検知する」（上記 Qiita）が解説している、
KyoshinEewViewer の揺れ検知（2022年12月時点の KyoshinMonitorWatchService.cs・RealtimeObservationPoint.cs・
KyoshinEvent.cs。MIT, Copyright (c) 2019 ingen084。全文は THIRD_PARTY_NOTICES.md の 3.5）の考え方に
沿った実装。algorithm="legacy"（従来の判定）と切り替えられる。記事とソースから読み取れる要点:
  1. 観測点ごとに直近約10秒（KyoshinEewViewer は10サンプル）の「最新値 − 最古値」を上昇幅（diff）とする。
  2. 自観測点の diff が kevi_trigger_diff（1.1）以上なら、近隣の観測点を確認する。
  3. 近隣は、半径50km以内の近い順に最大12点（東京都・神奈川県は生活振動が多いので15点）。
     近隣の diff が kevi_neighbor_diff（0.5）以上の点数が、
       min(有効な近隣数, max(有効な近隣数 / 3, 4))（東京都・神奈川県は / 1.5）
     以上なら「揺れている」と判定する。近隣が無い（離島など）観測点は diff が 2.0 以上で単独判定。
  4. 揺れている観測点は「イベント」にまとめる。近隣のイベントが複数あれば、最も古いイベントへ統合する。
     さらに、イベントどうしが250km以内にあれば統合する。
  5. 終了は観測点ごとの期限で管理する。揺れを検知するたびに「検知時の震度に応じた秒数」
     （震度の目安で 10/15/30/60/90 秒）だけ期限を延長する。上昇が止まって期限が切れた観測点は
     イベントから外れ、観測点が0件になったらイベントが終了する。
  6. 異常値（常に高い値を出し続ける観測点）は、直近の変化が小さく、周囲より3以上高い状態が続くとき
     一時的に検知の対象から外し、条件を外れたら戻す。
【このモジュールが discord.py / aiohttp に依存しない理由】
純粋な状態機械（ステートマシン）として実装し、単体テストしやすくする
ため。実際の画像デコード（ピクセル色→リアルタイム震度）は含まない。

呼び出し側は、一定間隔（例: 1〜2秒）ごとに
  1. 各観測点の現在のリアルタイム震度を得る（画像解析結果）
  2. EventManager.ingest(station_id, shindo, now) を呼ぶ
  3. EventManager.tick(now) を呼び、イベントの生成・更新・終了を検知する
という流れで使用する。
"""
from __future__ import annotations

import math
import uuid
import logging
from collections import deque
from dataclasses import dataclass, field

logger = logging.getLogger("QTLBot")


# ===============================
# 設定値（呼び出し側からオーバーライド可能）
# ===============================
@dataclass
class DetectorConfig:
    # ⚠️ 重要: 以下の震度関連のしきい値は全て「実震度値」（10倍していない値。
    # 例: 震度3なら 3.0）で統一している。
    history_window_sec: float = 25.0         # 過去何秒分の履歴を保持するか

    rise_threshold: float = 0.5              # 「上昇トリガー」とみなす実震度の上昇幅（基準値との差分）

    # 基準値(baseline)は「過去 baseline_window_start_sec 〜
    # baseline_window_end_sec 秒前」の範囲内サンプルの平均で計算する
    # （参考: https://qiita.com/ingen084/items/82985e8d3227c97c608d
    #  のHTML実装が採用するbaselineAvg方式）。単一の「N秒前ちょうどの値」
    # より、ノイズ1点に基準値が左右されにくく安定する。
    baseline_window_start_sec: float = 10.0
    baseline_window_end_sec: float = 25.0

    neighbor_trigger_count: int = 2          # 近隣で同時に何点上昇していれば「本物」とみなすか

    # イベントの生死判定はこれ1つだけ。イベントに属するいずれかの観測点で
    # 最後に「本物の上昇トリガー」が立ってから、この秒数が経過したら
    # イベントを終了する。
    event_timeout_sec: float = 60.0

    # 【2026-09-06 追加】起動直後のウォームアップ期間（秒）。
    # 起動直後は各観測点のhistoryが浅く、baseline_average()が「範囲内に
    # サンプルが無い場合は履歴中の最古の値をそのまま使う」フォールバックに
    # 頼らざるを得ない（Station.baseline_average参照）。この間は基準値が
    # 実質「起動直後にたまたま観測できた1点」でしかなく、揺れの上昇幅を
    # 正しく評価できないため、起動からこの秒数が経過するまでは「上昇
    # トリガー」が立ってもイベントの新規生成・確定を行わない
    # （ingest()自体は通常通り継続し、historyの蓄積は止めない）。
    # 0以下を指定するとウォームアップを無効化する（従来通りの挙動）。
    startup_warmup_sec: float = 0.0

    # 【2026-12-20 追加】距離重み付けスコアによる空間検証（上記 docstring 参照）。
    # score_enabled が False、または観測点に score_neighbors が登録されていない場合は、
    # 従来の判定（近隣K点のうちN点が同時に上昇）だけを行う。
    score_enabled: bool = False
    score_max_distance_km: float = 60.0       # 近隣として見る最大距離（km）
    score_peak_distance_km: float = 14.0      # 重みが最大（1.0）になる距離（km）
    score_max_neighbors: int = 50             # 近隣の最大点数
    score_threshold_ratio: float = 0.333333   # 閾値 = 有効な近隣の重み合計 × この値
    score_intensity_offset: float = -0.8      # 上昇した近隣の加点 = 重み × (上昇幅 - この値)
    score_no_change_penalty: float = 0.25     # 上昇していない近隣の減点 = 重み × この値
    # 近隣が「上昇した」とみなす上昇幅。None なら rise_threshold と同じ。
    score_min_diff: float | None = None
    # 有効な近隣の重み合計がこの値未満なら、近隣が疎（離島など）として、従来の判定だけにする。
    score_isolated_weight: float = 1.0

    # 【2026-12-20 追加】アルゴリズムの選択。"kevi" は KyoshinEewViewer の方式（上記 docstring）。
    # "legacy" は従来の判定（基準値との差分・K近傍・距離重み付けスコア）。
    algorithm: str = "legacy"
    kevi_diff_window_sec: float = 9.5          # diff の対象期間（KyoshinEewViewer は10サンプル＝約9秒）
    kevi_history_count: int = 10               # 異常値判定の平均を割る件数（履歴が足りない間は平均が小さくなる）
    kevi_stale_sec: float = 3.0                # 最新値がこの秒数より古ければ「欠測」とみなす
    kevi_trigger_diff: float = 1.1             # 自観測点が揺れの候補になる diff
    kevi_neighbor_diff: float = 0.5            # 近隣が「上昇した」とみなす diff
    kevi_neighbor_min_count: int = 4           # 必要な近隣の最小点数
    kevi_neighbor_divisor: float = 3.0         # 必要数 = max(有効な近隣数 / この値, 最小点数)
    kevi_dense_neighbor_divisor: float = 1.5   # 東京都・神奈川県（生活振動が多い）の除数
    kevi_isolated_diff: float = 2.0            # 近隣が無い観測点が単独で検知する diff
    kevi_outlier_diff: float = 1.0             # 異常値判定: 直近の変化がこの値未満
    kevi_outlier_floor: float = 3.0            # 異常値判定: 現在の値がこの値以上（近隣がある観測点）
    kevi_outlier_floor_isolated: float = 5.0   # 同上（近隣が無い観測点）
    kevi_outlier_avg_range: float = 1.0        # 異常値判定: |平均 − 現在の値| がこの値以内
    kevi_outlier_neighbor_gap: float = 3.0     # 異常値判定: 近隣がすべて、現在の値よりこの値以上低い
    kevi_merge_distance_km: float = 250.0      # この距離以内のイベントどうしを統合する
    # 期限（検知時の震度で決まる）。境界は (Weak, Medium, Strong, Stronger) の下限。
    kevi_level_bounds: tuple = (-1.0, 0.5, 2.5, 4.5)
    kevi_expire_sec: tuple = (10.0, 15.0, 30.0, 60.0, 90.0)   # Weaker, Weak, Medium, Strong, Stronger

    # ブラックリスト（機器異常疑いの観測点を検知対象から除外する）関連。
    blacklist_shindo_threshold: float = 3.0         # 震度3以上
    blacklist_shindo_threshold_island: float = 4.5  # 離島は震度5弱以上
    blacklist_flat_diff: float = 0.3                # 「ほぼ変化なし」とみなす上昇幅の上限

    # フェーズ境界（実震度値）。
    # 【2026-10-17変更】5段階（Weaker/Weak/Medium/Strong/Stronger）から次の4段階へ変更:
    #   Weak     : 弱い揺れ        （震度0以下相当）
    #   Medium   : 揺れ            （震度1以上4以下相当）
    #   Strong   : 強い揺れ        （震度5弱以上5強以下相当）
    #   Stronger : 非常に強い揺れ  （震度6弱以上相当）
    # 境界は計測震度の階級の区切り（0.5 / 4.5 / 5.5）。ここは内部の判定のみで、
    # 通知・ログには震度階級への換算結果を出さない（定性的なフェーズ名のみ）。
    phase_bounds: dict = field(default_factory=lambda: {
        "Weak":      -3.0,  # 実震度0.5未満（下限は変換範囲の最小値）
        "Medium":     0.5,  # 実震度0.5以上4.5未満
        "Strong":     4.5,  # 実震度4.5以上5.5未満
        "Stronger":   5.5,  # 実震度5.5以上
    })


def _distance_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """2点間の大圏距離（km）。"""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = (math.sin((p2 - p1) / 2) ** 2
         + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2)
    return 2 * 6371.0 * math.asin(min(1.0, math.sqrt(a)))


def distance_weight(distance_km: float, peak_km: float, max_km: float) -> float:
    """距離に基づく近隣の重み（0.0〜1.0）。

    0km で 0、peak_km で 1.0（最大）、max_km 以上で 0。近すぎる点（色ノイズが相関しやすい・
    生活振動の影響を受ける）と、遠すぎる点（相関が下がる）の重みを下げる。
    """
    if distance_km <= 0 or distance_km >= max_km or max_km <= peak_km:
        return 0.0
    if distance_km <= peak_km:
        return distance_km / peak_km
    return (max_km - distance_km) / (max_km - peak_km)


def _phase_from_shindo(shindo: float, config: DetectorConfig) -> str:
    """実震度値（10倍していない値。例: 震度3なら3.0）からフェーズ名を判定する。"""
    ordered = sorted(config.phase_bounds.items(), key=lambda kv: kv[1])
    phase = ordered[0][0]   # 最弱のフェーズ（どの境界にも届かない値もここに入る）
    for name, bound in ordered:
        if shindo >= bound:
            phase = name
    return phase


@dataclass
class Station:
    """観測点1件分の状態。"""
    station_id: str
    neighbors: list[str] = field(default_factory=list)
    is_island: bool = False        # 離島判定（ブラックリスト閾値切り替え用）

    history: deque = field(default_factory=deque)  # [(timestamp, shindo), ...]
    event_id: str | None = None
    blacklisted: bool = False
    _rose_this_tick: bool = False   # このtickで上昇トリガーが立ったか（基準値との差分のみで判定。
                                     # 震度の絶対値による無条件の救済は行わない＝自己終息する）
    _flat_and_high: bool = False    # ブラックリスト判定の仮フラグ
    _last_diff: float = 0.0         # 直近の ingest で計算した、基準値との差分（スコア計算用）
    # --- algorithm="kevi" 用 ---
    near_points: list | None = None  # 近隣（半径50km以内の近い順・最大12点）の観測点コード。None は未計算
    dense_region: bool = False       # 東京都・神奈川県（生活振動が多く、近隣の必要数を増やす）
    location: tuple | None = None    # (緯度, 経度)。イベントどうしの距離統合に使う
    evented_at: float = 0.0
    expire_at: float = 0.0
    _kevi_latest: float | None = None   # 欠測でなければ最新値
    _kevi_diff: float = 0.0             # 直近約10秒の「最新値 − 最古値」
    _kevi_avg: float = 0.0
    # 距離重み付けスコア用の近隣 [(観測点コード, 重み), ...]。空なら従来の判定のみ。
    score_neighbors: list = field(default_factory=list)

    def push(self, now: float, shindo: float, window_sec: float) -> None:
        self.history.append((now, shindo))
        cutoff = now - window_sec * 1.5  # 少し余裕を持って古いものを捨てる
        while self.history and self.history[0][0] < cutoff:
            self.history.popleft()

    def baseline_average(self, now: float, window_start_sec: float, window_end_sec: float) -> float | None:
        """
        (now - window_end_sec) <= t <= (now - window_start_sec) の範囲に
        存在するサンプルの平均値を返す。範囲内にサンプルが1つも無い場合は
        履歴中の最古の値（存在すれば）にフォールバックする。全く履歴が
        無い場合は None を返す。
        """
        if not self.history:
            return None
        lower = now - window_end_sec
        upper = now - window_start_sec
        samples = [v for t, v in self.history if lower <= t <= upper]
        if samples:
            return sum(samples) / len(samples)
        return self.history[0][1]

    @property
    def current_shindo(self) -> float | None:
        return self.history[-1][1] if self.history else None


@dataclass
class SeismicEvent:
    """揺れ検知イベント（1つの地震に対応する観測点群のまとまり）。"""
    event_id: str
    created_at: float
    member_station_ids: set[str] = field(default_factory=set)
    max_shindo: float = -999.0
    phase: str = "Weak"
    last_updated_at: float = 0.0

    # イベントの生死を決めるたった1つの値。イベントに属する
    # いずれかの観測点で本物の上昇トリガーが立つたびに now で更新する。
    # tick() はこれだけを見て「now - last_rise_at > event_timeout_sec」
    # なら問答無用でイベントを終了する。
    last_rise_at: float = 0.0

    def update_max(self, shindo: float, config: DetectorConfig, now: float) -> None:
        if shindo > self.max_shindo:
            self.max_shindo = shindo
            self.phase = _phase_from_shindo(shindo, config)
        self.last_updated_at = now


class EventManager:
    """
    観測点群を管理し、震度上昇の検知・イベントの生成/更新/マージ/終了を制御する。

    使い方:
        mgr = EventManager(config)
        mgr.register_station("g0_0", neighbors=["g1_0", "g0_1", "g1_1"])
        ...
        while True:
            for sid, shindo in get_current_readings().items():
                mgr.ingest(sid, shindo, now=time.monotonic())
            changes = mgr.tick(now=time.monotonic())
            for change in changes:
                if change.kind == "created":
                    start_kyoshin_image_loop(change.event)
                elif change.kind == "ended":
                    stop_kyoshin_image_loop(change.event_id)
    """

    def __init__(self, config: DetectorConfig | None = None):
        self.config = config or DetectorConfig()
        self.stations: dict[str, Station] = {}
        self.events: dict[str, SeismicEvent] = {}

        # 起動ウォームアップ管理（tick()の初回呼び出し時刻を起点とする）。
        self._started_at: float | None = None
        self._warmup_ended_logged = False

    # ===============================
    # 観測点登録（静的データ）
    # ===============================
    def register_station(
        self,
        station_id: str,
        neighbors: list[str] | None = None,
        is_island: bool = False,
        score_neighbors: list[tuple[str, float]] | None = None,
        near_points: list[str] | None = None,
        dense_region: bool = False,
        location: tuple[float, float] | None = None,
    ) -> None:
        self.stations[station_id] = Station(
            station_id=station_id,
            neighbors=neighbors or [],
            is_island=is_island,
            score_neighbors=score_neighbors or [],
            near_points=near_points,
            dense_region=dense_region,
            location=location,
        )

    # ===============================
    # 観測値の取り込み
    # ===============================
    def ingest(self, station_id: str, shindo: float, now: float) -> None:
        """
        観測点の最新の実震度を取り込む。「上昇トリガーが立ったか」は
        基準値（過去10〜25秒平均）との差分のみで判定する。震度の絶対値が
        高いというだけで無条件に上昇扱いにする特例は設けない
        （そうした特例は、震度が高止まりし続ける限り上昇判定を永久に
        真にし続けてしまい、「検知が終わらないバグ」の直接原因になる
        ため、意図的に排除している）。
        """
        if self.config.algorithm == "kevi":
            # kevi では異常値の一時除外から復帰できるよう、除外中の観測点の履歴も蓄積する。
            # diff などの計算は tick() で行う。
            kst = self.stations.get(station_id)
            if kst is not None:
                kst.push(now, shindo, self.config.history_window_sec)
            return
        station = self.stations.get(station_id)
        if station is None or station.blacklisted:
            return

        if not station.history:
            # 初回データ点: 判定材料が無いため、上昇なし・ブラックリスト判定もスキップする。
            diff = 0.0
            has_baseline = False
        else:
            prev = station.baseline_average(
                now,
                self.config.baseline_window_start_sec,
                self.config.baseline_window_end_sec,
            )
            if prev is None:
                prev = station.history[0][1]
            diff = shindo - prev
            has_baseline = True

        station.push(now, shindo, self.config.history_window_sec)

        if has_baseline:
            # ── ブラックリスト判定 ──
            # 「周囲無反応 + 過去10〜25秒でほぼ変化なし + 現在値が異常に高い」
            # 観測点は機器異常とみなす。周囲の反応有無は tick() 側で分かる
            # ため、ここでは「フラット + 高震度」のみ仮チェックし、実際の
            # 除外は tick() 内で近隣の非反応を確認してから行う。
            threshold = self.config.blacklist_shindo_threshold_island if station.is_island \
                else self.config.blacklist_shindo_threshold
            station._flat_and_high = (abs(diff) < self.config.blacklist_flat_diff and shindo >= threshold)

            # 「上昇トリガー」は基準値との差分のみで判定する。
            station._rose_this_tick = diff >= self.config.rise_threshold
            station._last_diff = diff
        else:
            station._flat_and_high = False
            station._rose_this_tick = False
            station._last_diff = 0.0

    # ===============================
    # tick: イベントの生成・更新・マージ・終了判定
    # ===============================
    def tick(self, now: float) -> list["_Change"]:
        changes: list[_Change] = []

        # ── 起動ウォームアップ判定 ──
        # tick() が初めて呼ばれた時刻を「起動時刻」とみなす
        # （呼び出し側のポーリングループが起動直後から回り始めるため、
        # Bot/監視ループの起動時刻とほぼ一致する）。
        if self._started_at is None:
            self._started_at = now
            if self.config.startup_warmup_sec > 0:
                logger.info(
                    f"KyoshinDetector: 起動ウォームアップを開始します"
                    f"（{self.config.startup_warmup_sec:.1f}秒間、揺れ検知イベントの新規生成・"
                    f"確定を抑制します。観測点の履歴蓄積は継続します）"
                )

        in_warmup = (
            self.config.startup_warmup_sec > 0
            and (now - self._started_at) < self.config.startup_warmup_sec
        )
        if (
            not in_warmup
            and self.config.startup_warmup_sec > 0
            and not self._warmup_ended_logged
        ):
            self._warmup_ended_logged = True
            logger.info(
                "KyoshinDetector: 起動ウォームアップが終了しました。揺れ検知イベントの新規生成・確定を有効化します"
            )

        if self.config.algorithm == "kevi":
            return self._tick_kevi(now, in_warmup, changes)

        risen_ids = {sid for sid, st in self.stations.items() if st._rose_this_tick}

        confirmed_ids: list[str] = []
        if not in_warmup:
            # ── ブラックリスト化（周囲が無反応なのに単独でフラット&高震度） ──
            # 既にイベントに参加中の観測点は、進行中の地震で震度が高止まりしている
            # 可能性があるため、ブラックリスト判定の対象から除外する。
            for sid, st in list(self.stations.items()):
                if st.blacklisted:
                    # 既にブラックリスト化済みの観測点は ingest() 側で早期returnされ、
                    # _flat_and_high が最後の値のまま凍結され続ける。ここで除外しないと
                    # 毎tick同じ条件が成立し続け、警告ログが無限に出続けてしまう。
                    continue
                if st.event_id is not None:
                    continue
                if st._flat_and_high:
                    neighbor_active = any(
                        self.stations[n]._rose_this_tick or self.stations[n].event_id is not None
                        for n in st.neighbors if n in self.stations
                    )
                    if not neighbor_active:
                        st.blacklisted = True
                        logger.warning(f"KyoshinDetector: 観測点 {sid} をブラックリスト化しました（機器異常疑い）")

            # ── 空間クロスバリデーション: 上昇トリガー成立の判定 ──
            # risen_ids は基準値との差分のみで決まる「edge」な集合であり、
            # 震度が変化しなくなれば diff は自然にゼロへ近づいて risen_ids から
            # 自然に外れる（＝この集合自体がstale化しない設計になっている）。
            for sid in risen_ids:
                st = self.stations[sid]
                if st.blacklisted:
                    continue
                neighbor_rise_count = sum(1 for n in st.neighbors if n in risen_ids)
                if (
                    neighbor_rise_count >= self.config.neighbor_trigger_count
                    and self._passes_score(st)
                ):
                    confirmed_ids.append(sid)

        # ── イベント割当 / 新規作成 / マージ ──
        for sid in confirmed_ids:
            st = self.stations[sid]
            neighbor_event_ids = {
                self.stations[n].event_id
                for n in st.neighbors
                if n in self.stations and self.stations[n].event_id is not None
            }
            if st.event_id is not None:
                neighbor_event_ids.add(st.event_id)

            if not neighbor_event_ids:
                # 新規イベント生成
                ev = SeismicEvent(
                    event_id=str(uuid.uuid4()),
                    created_at=now,
                    member_station_ids={sid},
                    last_rise_at=now,
                )
                ev.update_max(st.current_shindo, self.config, now)
                self.events[ev.event_id] = ev
                st.event_id = ev.event_id
                changes.append(_Change("created", ev.event_id, ev))
            else:
                # 既存イベントに割当（複数隣接していれば最古のイベントへマージ）
                target_event_id = min(
                    neighbor_event_ids, key=lambda eid: self.events[eid].created_at
                )
                for eid in neighbor_event_ids:
                    if eid != target_event_id:
                        self._merge_events(target_event_id, eid, now, changes)
                target_event = self.events[target_event_id]
                target_event.member_station_ids.add(sid)
                target_event.last_rise_at = now  # このイベントで「本物の上昇」が今起きた
                st.event_id = target_event_id
                target_event.update_max(st.current_shindo, self.config, now)
                changes.append(_Change("updated", target_event_id, target_event))

        # ── イベント終了判定（唯一の条件: 最後の上昇からevent_timeout_sec経過） ──
        # 観測点ごとの個別タイマーは一切持たない。イベント1つにつき
        # last_rise_at という1つの値だけを見るため、判定ロジックは
        # ここ1箇所に集約される。
        for eid, ev in list(self.events.items()):
            if now - ev.last_rise_at > self.config.event_timeout_sec:
                for sid in ev.member_station_ids:
                    st = self.stations.get(sid)
                    if st is not None:
                        st.event_id = None
                del self.events[eid]
                changes.append(_Change("ended", eid, ev))

        return changes

    # ------------------------------------------------------------------
    # algorithm="kevi": KyoshinEewViewer（2022年12月時点）の検知アルゴリズム
    # ------------------------------------------------------------------
    def _kevi_expire_sec(self, shindo: float) -> float:
        """検知時の震度に応じた、観測点の期限の延長秒数。"""
        level = sum(1 for bound in self.config.kevi_level_bounds if shindo > bound)
        return self.config.kevi_expire_sec[level]

    def _kevi_refresh(self, st: Station, now: float) -> None:
        """観測点の最新値・直近約10秒の上昇幅（diff）・平均を更新する。"""
        cfg = self.config
        if not st.history:
            st._kevi_latest, st._kevi_diff, st._kevi_avg = None, 0.0, 0.0
            return
        t_last, v_last = st.history[-1]
        samples = [v for t, v in st.history if now - t <= cfg.kevi_diff_window_sec]
        fresh = (now - t_last) <= cfg.kevi_stale_sec
        st._kevi_latest = v_last if fresh else None
        st._kevi_diff = (samples[-1] - samples[0]) if (fresh and len(samples) >= 2) else 0.0
        st._kevi_avg = sum(samples) / cfg.kevi_history_count if samples else 0.0

    def _kevi_is_outlier(self, st: Station) -> bool:
        """異常値（常に高い値を出し続ける観測点）の条件に合うか。"""
        cfg = self.config
        latest = st._kevi_latest
        if latest is None or st._kevi_diff >= cfg.kevi_outlier_diff or st.event_id is not None:
            return False
        has_near = bool(st.near_points)
        if latest < (cfg.kevi_outlier_floor if has_near else cfg.kevi_outlier_floor_isolated):
            return False
        if abs(st._kevi_avg - latest) > cfg.kevi_outlier_avg_range:
            return False
        if st.blacklisted or not has_near:
            return True
        for code in st.near_points:
            n = self.stations.get(code)
            n_latest = n._kevi_latest if n is not None else None
            # 近隣が欠測のときは「周囲より高い」とは言えない（条件を満たさない）
            if n_latest is None or (latest - n_latest) < cfg.kevi_outlier_neighbor_gap:
                return False
        return True

    def _kevi_add_point(self, ev: SeismicEvent, st: Station, now: float) -> None:
        """観測点をイベントに追加（または期限を延長）し、イベントの最大値・強さを更新する。"""
        latest = st._kevi_latest
        ev.member_station_ids.add(st.station_id)
        st.event_id = ev.event_id
        st.evented_at = now
        st.expire_at = max(st.expire_at, now + self._kevi_expire_sec(latest))
        ev.update_max(latest, self.config, now)
        ev.last_rise_at = now

    def _kevi_leave(self, st: Station, changes: list["_Change"]) -> None:
        """観測点をイベントから外す。観測点が0件になったらイベントを終了する。"""
        eid = st.event_id
        st.event_id = None
        st.expire_at = 0.0
        ev = self.events.get(eid) if eid is not None else None
        if ev is None:
            return
        ev.member_station_ids.discard(st.station_id)
        if not ev.member_station_ids:
            del self.events[eid]
            changes.append(_Change("ended", eid, ev))

    def _kevi_required_count(self, st: Station, available: int) -> int:
        cfg = self.config
        divisor = cfg.kevi_dense_neighbor_divisor if st.dense_region else cfg.kevi_neighbor_divisor
        if st.dense_region:
            wanted = int(max(available / divisor, cfg.kevi_neighbor_min_count))
        else:
            wanted = max(int(available / divisor), cfg.kevi_neighbor_min_count)
        return min(available, wanted)

    def _tick_kevi(self, now: float, in_warmup: bool, changes: list["_Change"]) -> list["_Change"]:
        cfg = self.config
        stations = self.stations
        for st in stations.values():
            self._kevi_refresh(st, now)

        # 異常値の一時除外（条件を外れたら戻す）。除外した観測点数が変わったときだけログに残す。
        disabled_before = sum(1 for st in stations.values() if st.blacklisted)
        for st in stations.values():
            if self._kevi_is_outlier(st):
                st.blacklisted = True
            elif st._kevi_latest is not None and st.blacklisted:
                st.blacklisted = False
        disabled_after = sum(1 for st in stations.values() if st.blacklisted)
        if disabled_after != disabled_before:
            logger.info(f"KyoshinDetector: 異常値の疑いで一時的に検知から除外している観測点: {disabled_after}点")

        touched: dict[str, SeismicEvent] = {}
        for sid, st in list(stations.items()):
            if st.blacklisted:
                continue
            if st._kevi_diff < cfg.kevi_trigger_diff:
                # 上昇が止まった観測点は、期限が切れたらイベントから外れる
                if st.event_id is not None and (st.evented_at > now or st.expire_at < now):
                    self._kevi_leave(st, changes)
                continue
            if st.near_points is None or st._kevi_latest is None or in_warmup:
                continue

            available = sum(1 for n in st.near_points if n in stations and stations[n].history)
            if available == 0:
                # 近隣が無い観測点（離島など）は、大きく上昇したときだけ単独で検知する
                if st._kevi_diff >= cfg.kevi_isolated_diff and st.event_id is None:
                    self._kevi_create(st, now, changes)
                continue

            rising = [
                stations[n] for n in st.near_points
                if n in stations and not stations[n].blacklisted
                and stations[n]._kevi_diff >= cfg.kevi_neighbor_diff
            ]
            if len(rising) < self._kevi_required_count(st, available):
                continue

            # ここで「揺れている」と判定。自分と、上昇した近隣のイベントを集めて統合する。
            event_ids: list[str] = []
            if st.event_id is not None:
                event_ids.append(st.event_id)
            for n in rising:
                if n.event_id is not None and n.event_id not in event_ids:
                    event_ids.append(n.event_id)
            event_ids = [eid for eid in event_ids if eid in self.events]
            if not event_ids:
                self._kevi_create(st, now, changes)
                continue
            keep_id = min(event_ids, key=lambda eid: self.events[eid].created_at)
            for eid in event_ids:
                if eid != keep_id:
                    self._merge_events(keep_id, eid, now, changes)
            self._kevi_add_point(self.events[keep_id], st, now)
            touched[keep_id] = self.events[keep_id]

        self._kevi_merge_nearby_events(now, changes)
        for eid, ev in touched.items():
            if eid in self.events:
                changes.append(_Change("updated", eid, ev))
        return changes

    def _kevi_create(self, st: Station, now: float, changes: list["_Change"]) -> None:
        ev = SeismicEvent(event_id=str(uuid.uuid4()), created_at=now, last_rise_at=now)
        self.events[ev.event_id] = ev
        self._kevi_add_point(ev, st, now)
        changes.append(_Change("created", ev.event_id, ev))

    def _kevi_event_bbox(self, ev: SeismicEvent):
        pts = [self.stations[sid].location for sid in ev.member_station_ids
               if sid in self.stations and self.stations[sid].location is not None]
        if not pts:
            return None, []
        lats = [p[0] for p in pts]
        lons = [p[1] for p in pts]
        return (min(lats), max(lats), min(lons), max(lons)), pts

    def _kevi_events_nearby(self, a: SeismicEvent, b: SeismicEvent) -> bool:
        """2つのイベントに、kevi_merge_distance_km 以内の観測点の組があるか。"""
        limit = self.config.kevi_merge_distance_km
        box_a, pts_a = self._kevi_event_bbox(a)
        box_b, pts_b = self._kevi_event_bbox(b)
        if box_a is None or box_b is None:
            return False
        # 外接矩形を limit だけ広げて重ならなければ、近くない（高速な除外）
        lat_margin = limit / 111.0
        max_abs_lat = max(abs(box_a[0]), abs(box_a[1]), abs(box_b[0]), abs(box_b[1]))
        lon_margin = lat_margin / max(0.2, math.cos(math.radians(min(max_abs_lat, 80.0))))
        if (box_a[1] + lat_margin < box_b[0] or box_b[1] + lat_margin < box_a[0]
                or box_a[3] + lon_margin < box_b[2] or box_b[3] + lon_margin < box_a[2]):
            return False
        for la, lo in pts_a:
            for lb, lob in pts_b:
                if _distance_km(la, lo, lb, lob) <= limit:
                    return True
        return False

    def _kevi_merge_nearby_events(self, now: float, changes: list["_Change"]) -> None:
        """近くにある（kevi_merge_distance_km 以内）イベントどうしを、古い方へ統合する。"""
        if len(self.events) < 2 or self.config.kevi_merge_distance_km <= 0:
            return
        for ev in sorted(list(self.events.values()), key=lambda e: e.created_at):
            if ev.event_id not in self.events:
                continue
            for other in list(self.events.values()):
                if other.event_id == ev.event_id or other.event_id not in self.events:
                    continue
                if self._kevi_events_nearby(ev, other):
                    older, newer = sorted((ev, other), key=lambda e: e.created_at)
                    self._merge_events(older.event_id, newer.event_id, now, changes)
                    if ev.event_id not in self.events:
                        break

    def _passes_score(self, st: Station) -> bool:
        """距離重み付けスコアによる空間検証。通れば True。

        従来の判定（近隣K点のうちN点が同時に上昇）を満たした観測点に対する追加の絞り込み。
        無効のとき・近隣情報が無いとき・近隣が疎なとき（離島など）は、常に True（従来どおり）。
        """
        cfg = self.config
        if not cfg.score_enabled or not st.score_neighbors:
            return True
        min_diff = cfg.score_min_diff if cfg.score_min_diff is not None else cfg.rise_threshold
        total_weight = 0.0
        score = 0.0
        penalty = 0.0
        for code, weight in st.score_neighbors:
            ns = self.stations.get(code)
            if ns is None or ns.blacklisted or not ns.history or weight <= 0:
                continue
            total_weight += weight
            if ns._last_diff >= min_diff:
                score += weight * (ns._last_diff - cfg.score_intensity_offset)
            else:
                penalty += weight * cfg.score_no_change_penalty
        if total_weight < cfg.score_isolated_weight:
            return True
        return (score - penalty) >= total_weight * cfg.score_threshold_ratio

    def _merge_events(self, keep_id: str, drop_id: str, now: float, changes: list["_Change"]) -> None:
        """drop_id のイベントを keep_id へマージする（keep_id が古い方である前提）。"""
        if keep_id == drop_id or drop_id not in self.events:
            return
        keep_ev = self.events[keep_id]
        drop_ev = self.events.pop(drop_id)
        for sid in drop_ev.member_station_ids:
            self.stations[sid].event_id = keep_id
            keep_ev.member_station_ids.add(sid)
        if drop_ev.max_shindo > keep_ev.max_shindo:
            keep_ev.update_max(drop_ev.max_shindo, self.config, now)
        keep_ev.last_rise_at = max(keep_ev.last_rise_at, drop_ev.last_rise_at)
        logger.info(f"KyoshinDetector: イベント {drop_id} を {keep_id} にマージしました")
        changes.append(_Change("merged", keep_id, keep_ev, merged_from=drop_id))


@dataclass
class _Change:
    """tick() が返すイベントライフサイクルの変化通知。"""
    kind: str            # "created" | "updated" | "merged" | "ended"
    event_id: str
    event: SeismicEvent | None = None
    merged_from: str | None = None
