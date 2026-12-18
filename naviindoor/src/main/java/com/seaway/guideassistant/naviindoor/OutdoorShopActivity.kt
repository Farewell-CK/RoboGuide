package com.seaway.guideassistant.naviindoor

import android.Manifest
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.graphics.Color
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.os.SystemClock
import android.view.View
import android.widget.*
import androidx.activity.result.contract.ActivityResultContracts
import androidx.appcompat.app.AppCompatActivity
import androidx.appcompat.app.AlertDialog
import androidx.camera.view.PreviewView
import androidx.core.content.ContextCompat
import com.google.android.gms.tasks.Tasks
import com.google.mlkit.vision.common.InputImage
import com.google.mlkit.vision.text.TextRecognition
import com.google.mlkit.vision.text.chinese.ChineseTextRecognizerOptions
import com.seaway.guideassistant.naviindoor.core.*
import com.seaway.guideassistant.naviindoor.data.*
import com.seaway.guideassistant.naviindoor.runtime.*
import java.io.File
import java.time.Instant
import java.util.Locale
import java.util.concurrent.Executors
import java.util.concurrent.TimeUnit

data class StartRecordingInfo(val name: String = "起点路线", val views: MutableList<StartView> = mutableListOf(),
    var position: RoutePosition? = null, val featureProfile: String? = null)

/** The final approach uses the rear camera and the existing NAVI feature service. */
class OutdoorShopActivity : AppCompatActivity() {
    companion object {
        const val RESULT_TARGET_KEY = "shop_target_key"
        fun intent(context: Context, target: OutdoorShopTarget, collect: Boolean): Intent =
            Intent(context, OutdoorShopActivity::class.java)
                .putExtra("name", target.name).putExtra("address", target.address)
                .putExtra("latitude", target.latitude).putExtra("longitude", target.longitude)
                .putExtra("collect", collect)
        fun hasRoute(context: Context, target: OutdoorShopTarget): Boolean = runCatching {
            val prefs = NaviPreferences(context)
            val user = prefs.session?.userId ?: return false
            OutdoorRouteStore(File(context.filesDir, "outdoor-routes"),
                target.storageKey(user, prefs.connection.database)).loadAll().isNotEmpty()
        }.getOrDefault(false)
    }

    private val worker = Executors.newSingleThreadExecutor()
    private val cameraWorker = Executors.newSingleThreadExecutor()
    private val ocrWorker = Executors.newSingleThreadExecutor()
    private data class CornerCapture(val turn: Turn, val views: MutableList<RawView> = mutableListOf())
    private var cornerCapture: CornerCapture? = null
    private val handler = Handler(Looper.getMainLooper())
    private val recognizer by lazy { TextRecognition.getClient(ChineseTextRecognizerOptions.Builder().build()) }
    private var camera: NaviCamera? = null
    private var api: NaviApi? = null
    private var speech: NaviSpeech? = null
    private var sensors: NaviSensors? = null
    private var session: OutdoorRouteSession? = null
    private var route: OutdoorRoute? = null
    private var draft: RouteDraft? = null
    private lateinit var prefs: NaviPreferences
    private lateinit var target: OutdoorShopTarget
    private lateinit var store: OutdoorRouteStore
    private lateinit var targetKey: String
    private lateinit var preview: PreviewView
    private lateinit var status: TextView
    private lateinit var details: TextView
    private lateinit var comparison: MatchComparison
    private lateinit var sign: EditText
    private lateinit var action: Button
    private lateinit var finishRecording: Button
    private lateinit var confirm: Button
    private lateinit var doorCapture: Button
    private var draftDoor: ShopDoorReference? = null
    private var pendingDoor: ShopDoorReference? = null
    private var collectionMode = false
    private var ready = false
    private var busy = false
    private var running = false
    private var active = false
    private var generation = 0
    private var matchedAt = -1L
    private var nextTurn: Turn? = null
    private var locator: OutdoorRouteLocator? = null
    private var routeFilter: String? = null
    private var draftInfo = StartRecordingInfo()
    private val capturePolicy = OutdoorCapturePolicy()
    private data class LiveFrame(val bytes: ByteArray, val at: Long, val heading: Double?, val steps: Int)
    private var latestFrame: LiveFrame? = null
    private var lastProcessedFrame = -1L
    private var lastRequestAt = -1L
    private var lastOcrAt = -1L
    private var consumedOcrAt = -1L
    private var lastOcrText = ""
    private var ocrBusy = false
    private var runNumber = 0
    private var startReady: RouteFix? = null
    private var startReadyAt = -1L
    private var startReadySteps = 0
    private var locateMidroute = false
    private var previousGuide: OutdoorGuideMode? = null

    private val permission = registerForActivityResult(ActivityResultContracts.RequestMultiplePermissions()) {
        if (ContextCompat.checkSelfPermission(this, Manifest.permission.CAMERA) == PackageManager.PERMISSION_GRANTED) {
            sensors?.start()
            bindCamera()
        } else status.text = "需要相机权限才能录制或跟踪路线。"
    }
    private fun dp(n: Int) = (n * resources.displayMetrics.density).toInt()
    private fun say(text: String, urgent: Boolean = false) { status.text = text; speech?.speak(text, force = urgent) }
    private fun button(root: LinearLayout, text: String, click: () -> Unit) = Button(this).apply {
        this.text = text
        setOnClickListener { click() }
        root.addView(this, LinearLayout.LayoutParams(-1, -2))
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        target = runCatching { OutdoorShopTarget(intent.getStringExtra("name").orEmpty(),
            intent.getStringExtra("address").orEmpty(), intent.getDoubleExtra("latitude", Double.NaN),
            intent.getDoubleExtra("longitude", Double.NaN)) }.getOrElse { finish(); return }
        collectionMode = intent.getBooleanExtra("collect", false)
        prefs = NaviPreferences(this)
        val root = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL; setPadding(dp(14), dp(8), dp(14), dp(8))
            setBackgroundColor(Color.WHITE)
        }
        fun label(text: String, size: Float = 16f) = TextView(this).apply {
            this.text = text; textSize = size; setTextColor(Color.BLACK)
            setPadding(0, dp(4), 0, dp(4)); root.addView(this)
        }
        label(if (collectionMode) "录制店门最后10米" else "最后10米视觉导航", 22f)
        label(target.name + " · " + target.address, 15f).maxLines = 2
        status = label("正在准备……").apply { accessibilityLiveRegion = View.ACCESSIBILITY_LIVE_REGION_POLITE }
        status.maxLines = 3
        details = label("", 13f).apply { maxLines = 10 }
        if (!collectionMode) {
            details.visibility = View.GONE
            button(root, "显示识别详情") {
                details.visibility = if (details.visibility == View.VISIBLE) View.GONE else View.VISIBLE
            }
        }
        sign = EditText(this).apply {
            hint = "店门招牌文字（至少两个字，按实际招牌填写）"
            setText(storefrontName(target.name)); setSingleLine(true); visibility = if (collectionMode) View.VISIBLE else View.GONE
            root.addView(this)
        }
        preview = PreviewView(this)
        root.addView(preview, LinearLayout.LayoutParams(-1, dp(280)))
        comparison = MatchComparison(this)
        root.addView(comparison)
        if (!collectionMode) root.addView(Switch(this).apply {
            text = "测试画面对照"
            setOnCheckedChangeListener { _, checked ->
                comparison.visibility = if (checked) View.VISIBLE else View.GONE
                if (!checked) comparison.clear()
            }
        })
        action = button(root, if (collectionMode) "开始录制 / 继续草稿" else "开始视觉导航") { toggle() }
        if (collectionMode) {
            val turns = LinearLayout(this)
            root.addView(turns)
            listOf("标记左转" to Turn.left, "标记直行" to Turn.straight, "标记右转" to Turn.right).forEach { (text, turn) ->
                turns.addView(Button(this).apply {
                    this.text = text
                    setOnClickListener {
                        if (running) { nextTurn = turn; status.text = "下一参考点：" + text }
                    }
                }, LinearLayout.LayoutParams(0, -2, 1f))
            }
            button(root, "采集拐角：转前、转中、转后") { beginCornerCapture() }
        }
        doorCapture = button(root, if (collectionMode) "采集店门与招牌" else "补采店门与招牌") { captureDoorReference() }
        finishRecording = button(root, "已到店门，保存路线") { saveRoute() }.apply {
            visibility = if (collectionMode) View.VISIBLE else View.GONE
        }
        val routeActions = LinearLayout(this).apply { orientation = LinearLayout.HORIZONTAL }
        root.addView(routeActions)
        button(routeActions, "路线列表") { showRoutes() }.layoutParams = LinearLayout.LayoutParams(0, -2, 1f)
        if (collectionMode) {
            button(routeActions, "新增路线") { newRouteDialog() }.layoutParams = LinearLayout.LayoutParams(0, -2, 1f)
            button(root, "拍摄起点视角（至少3张）") { captureStart() }
        } else {
            button(root, "我已在途中，重新定位") {
                if (!busy) {
                    running = false; handler.removeCallbacks(tick)
                    startReady = null; session = null; locateMidroute = true
                    toggle()
                }
            }
        }
        confirm = button(root, "确认已找到目标入口") {
            if (matchedAt >= 0 && SystemClock.elapsedRealtime() - matchedAt <= 10_000) {
                setResult(RESULT_OK, Intent().putExtra(RESULT_TARGET_KEY, targetKey)); finish()
            } else {
                confirm.visibility = View.GONE; matchedAt = -1
                session?.interrupt(); say("确认结果已过期，请重新开始识别。")
            }
        }.apply { visibility = View.GONE }
        button(root, "返回室外导航") { finish() }
        setContentView(ScrollView(this).apply {
            isFillViewport = true
            addView(root, android.view.ViewGroup.LayoutParams(-1, -2))
        })
        val user = prefs.session?.userId
        if (user.isNullOrBlank() || runCatching { prefs.connection.validate() }.isFailure) {
            action.isEnabled = false; finishRecording.isEnabled = false; doorCapture.isEnabled = false
            status.text = "请先进入 NAVI，配置视觉服务和数据库并登录，再返回使用。"; return
        }
        targetKey = target.storageKey(user, prefs.connection.database)
        store = OutdoorRouteStore(File(filesDir, "outdoor-routes"), targetKey)
        route = store.load()
        if (collectionMode) {
            draft = runCatching { RouteDraft.load(store.draftDirectory) }.getOrNull()
            val savedSign = File(store.draftDirectory, "sign.txt")
            if (savedSign.isFile) sign.setText(savedSign.readText())
            draftDoor = runCatching { NaviJson.gson.fromJson(File(store.draftDirectory,
                "door-reference.json").readText(), ShopDoorReference::class.java) }.getOrNull()
        }
        if (collectionMode) {
            draftInfo = runCatching { NaviJson.gson.fromJson(File(store.draftDirectory, "start-info.json").readText(), StartRecordingInfo::class.java) }.getOrDefault(StartRecordingInfo())
            if (draft?.manifest?.id in store.loadAll().map { it.path.id } || draft?.manifest?.id?.let(store::isDeleted) == true) {
                draft = null; draftDoor = null; pendingDoor = null; draftInfo = StartRecordingInfo()
                File(store.draftDirectory, "door-reference.json").delete()
            }
        }
        api = NaviApi(prefs.connection, prefs, okhttp3.OkHttpClient.Builder()
            .connectTimeout(4, TimeUnit.SECONDS).readTimeout(6, TimeUnit.SECONDS)
            .callTimeout(7, TimeUnit.SECONDS).build())
        speech = NaviSpeech(this) {}.apply { enabled = prefs.voice }
        sensors = NaviSensors(this, walkingFallback = true) {}
        camera = NaviCamera(this, this, cameraWorker)
        idleStatus()
    }

    private fun idleStatus() {
        action.isEnabled = ready && !busy
        finishRecording.isEnabled = ready && !busy && (draft?.manifest?.samples?.size ?: 0) >= 3
        details.text = if (collectionMode) "草稿参考点：" + (draft?.manifest?.samples?.size ?: 0) + "/120"
            else "本店已保存路线：" + store.loadAll().size + "；开始后自动识别当前位置"
        status.text = if (collectionMode)
            "起点：" + draftInfo.name + "，已采集" + draftInfo.views.size + "个视角。先拍摄起点，再沿路线慢走，到店门采集入口与招牌后保存。"
            else if (store.loadAll().isEmpty()) "该店铺还没有路线，请从目的地搜索列表录制。"
            else "请先停留，识别已录制起点。选好路线并对齐方向后，点“开始行走”。"
        if (!collectionMode && store.loadAll().isEmpty()) action.isEnabled = false
    }

    private fun toggle() {
        if (!ready) return
        if (running) {
            runNumber++
            running = false; handler.removeCallbacks(tick)
            action.text = if (collectionMode) "继续录制" else "重新开始视觉导航"
            session?.interrupt(); say("已暂停，请停留在安全位置。"); return
        }
        if (busy) return
        runNumber++
        if (collectionMode) {
            if (normalizedShopText(sign.text.toString()).length < 2) { say("请填写店门招牌文字，至少两个字。"); return }
            if (draftInfo.views.size < 3) { say("请先在起点拍摄至少3个不同方向的画面。"); return }
            ensureDraft()
            File(store.draftDirectory, "sign.txt").writeText(sign.text.toString().trim())
            sign.isEnabled = false
        } else {
            val confirmed = startReady
            if (confirmed != null) {
                if (SystemClock.elapsedRealtime() - startReadyAt > 30_000 ||
                    (sensors?.steps ?: 0) - startReadySteps > 2) {
                    startReady = null; action.text = "重新识别起点"
                    say("请停下｜起点确认已过期或位置发生变化，请重新识别。", true)
                    return
                }
                val heading = latestFrame?.heading
                val age = latestFrame?.let { SystemClock.elapsedRealtime() - it.at } ?: Long.MAX_VALUE
                val departure = compactOutdoorPath(confirmed.route.path).waypoints[confirmed.index].heading
                if (heading == null || age > 1500 || kotlin.math.abs(relativeHeading(heading, departure)) > 20) {
                    say(if (heading == null || age > 1500) "请停留，等待相机和朝向恢复。"
                        else "请停留，向" + (if (relativeHeading(heading, departure) < 0) "左" else "右") +
                            "调整约" + kotlin.math.abs(relativeHeading(heading, departure)).toInt() + "度，再点开始行走。", true)
                    return
                }
                route = confirmed.route
                session = OutdoorRouteSession(confirmed.route.path, confirmed.route.expectedSign,
                    confirmed.route.doorReference?.let { listOf(it.embedding) }, confirmed.route.doorReference?.heading,
                    initialIndex = confirmed.index)
                startReady = null; previousGuide = null
                running = true; action.text = "暂停"; lastProcessedFrame = -1
                say("可以开始行走｜已确认" + confirmed.route.displayName + "的出发方向，请沿当前通道慢行。", true)
                handler.post(tick)
                return
            }
            val choices = store.loadAll().filter { routeFilter == null || it.path.id == routeFilter }
            if (choices.isEmpty()) return
            locator = OutdoorRouteLocator(choices, allowMidroute = locateMidroute); session = null; route = null
            lastOcrText = ""; lastOcrAt = -1; consumedOcrAt = -1
            say(if (locateMidroute) "请停下，正在重新识别途中位置。"
                else "请停留，正在匹配已录制起点，选好路线后再开始行走。")
        }
        latestFrame = null; lastProcessedFrame = -1
        running = true; matchedAt = -1; confirm.visibility = View.GONE
        action.text = "暂停"
        handler.post(tick)
    }

    private val tick = object : Runnable {
        override fun run() {
            if (!running || !active) return
            processLatest()
            handler.postDelayed(this, 100)
        }
    }

    private fun fingerprint(bytes: ByteArray): List<Double> {
        val original = BitmapFactory.decodeByteArray(bytes, 0, bytes.size) ?: error("无法读取画面")
        val tiny = Bitmap.createScaledBitmap(original, 16, 16, true)
        val pixels = IntArray(256)
        tiny.getPixels(pixels, 0, 16, 0, 0, 16, 16)
        if (tiny !== original) tiny.recycle()
        original.recycle()
        return pixels.map { pixel ->
            ((pixel ushr 16 and 255) * .299 + (pixel ushr 8 and 255) * .587 + (pixel and 255) * .114) / 255.0
        }
    }

    private fun processLatest() {
        if (busy || !ready) return
        val frame = latestFrame ?: return
        val now = SystemClock.elapsedRealtime()
        if (frame.at <= lastProcessedFrame || now - frame.at > 1500) return
        if (!collectionMode && lastRequestAt >= 0 && now - lastRequestAt < 900) return
        val heading = frame.heading
        if (heading == null || sensors?.accuracy == android.hardware.SensorManager.SENSOR_STATUS_UNRELIABLE) {
            session?.interrupt(); locator?.reset(); say("等待可靠朝向，请保持手机朝前并远离磁性物体。"); return
        }
        lastProcessedFrame = frame.at; lastRequestAt = now
        val token = generation
        val ownedRun = runNumber
        val turn = nextTurn
        val position = currentPosition()
        busy = true
        finishRecording.isEnabled = false
        val expected = route?.expectedSign?.takeIf { session?.shouldReadSign == true }
        if (!collectionMode && expected != null && !ocrBusy && (lastOcrAt < 0 || frame.at - lastOcrAt >= 2000)) {
            ocrBusy = true
            ocrWorker.execute {
                val text = readNavigationSign(frame.bytes, expected)
                runOnUiThread {
                    if (token == generation) {
                        ocrBusy = false
                        if (running && ownedRun == runNumber && route?.expectedSign == expected) {
                            lastOcrText = text; lastOcrAt = frame.at
                        }
                    }
                }
            }
        }
        val profiles = if (collectionMode) emptyList() else if (session != null) listOf(route!!.encodingProfile)
            else store.loadAll().filter { routeFilter == null || it.path.id == routeFilter }.map { it.encodingProfile }.distinct()
        val compare = comparison.visibility == View.VISIBLE
        var appended = false
        worker.execute {
            val result = runCatching {
                if (collectionMode) {
                    val changed = capturePolicy.shouldSave(frame.at, heading, fingerprint(frame.bytes), turn != null)
                    if (changed) {
                        val current = draft ?: error("录制草稿未建立")
                        require(current.manifest.samples.size < 120) { "最多120帧，请保存路线" }
                        current.append(prepareImage(frame.bytes, 720), heading, turn, frame.steps,
                            camera?.vio?.observation(frame.at)?.position)
                        appended = true
                    }
                    null
                } else {
                    val image = prepareImage(frame.bytes, 720)
                    profiles.associateWith { profile -> api!!.encodeScene(image, profile, preview = compare) }
                }
            }
            runOnUiThread resultUi@{
                if (token != generation || !active) return@resultUi
                busy = false
                // Paused capture/inference must not update or advance the next run.
                if (!running || ownedRun != runNumber) return@resultUi
                result.fold({ scenes ->
                    if (collectionMode) {
                        if (appended && nextTurn == turn) nextTurn = null
                        val count = draft!!.manifest.samples.size
                        details.text = draftInfo.name + " · 有效参考帧 " + count +
                            "/120\n普通3秒/转弯1秒；相似画面自动忽略"
                        finishRecording.isEnabled = count >= 3
                        if (count >= 120) { running = false; action.text = "请保存路线" }
                    } else if (SystemClock.elapsedRealtime() - frame.at > 3500) {
                        session?.interrupt(); locator?.reset()
                        say("识别结果延迟较大，请停下等待网络恢复。")
                    } else if (scenes != null && scenes.isNotEmpty()) {
                        val vector = (if (session != null) scenes[route!!.encodingProfile]!! else scenes.values.first()).embedding
                        if (session == null) {
                            val selection = locator?.observe(vector, heading, frame.at, position, scenes.mapValues { it.value.embedding }) ?: return@fold
                            val fix = selection.fix
                            details.text = "候选路线 " + store.loadAll().size +
                                " · 相似度 " + (selection.bestScore?.let { String.format(Locale.CHINA, "%.3f", it) } ?: "—")
                            if (fix == null) {
                                say(if (selection.ambiguous) "多个起点或路线画面相似，请停留并缓慢扫视另一方向。"
                                    else if (selection.confirming) "已识别附近位置，正在再次确认对应路线。"
                                    else if (locateMidroute) "请停下，正在重新识别途中位置，缓慢扫视前方。"
                                    else "请停留，正在寻找已录制起点，缓慢扫视前方。")
                                return@fold
                            }
                            route = fix.route
                            showComparison(fix.route, fix.referenceId ?: "missing-legacy-start-view",
                                scenes[fix.route.encodingProfile], "起点匹配：" + fix.route.displayName)
                            startReady = fix; running = false; handler.removeCallbacks(tick)
                            startReadyAt = frame.at; startReadySteps = frame.steps
                            locateMidroute = false
                            action.text = "开始行走"
                            say("起点或位置已确认｜已选择" + fix.route.displayName +
                                "。请保持停留，对齐出发方向后点“开始行走”。", true)
                            return@fold
                        }
                        val text = if (lastOcrAt > consumedOcrAt && frame.at - lastOcrAt in 0..8000) {
                            consumedOcrAt = lastOcrAt; lastOcrText
                        } else ""
                        val vio = camera?.vio?.observation(frame.at) ?: VioObservation(frame.at, VioState.unavailable)
                        val update = session!!.observe(vector, text, frame.at, frame.steps, heading, vio, local = emptyMap())
                        val referenceId = if (update.guideMode == OutdoorGuideMode.entrance && route!!.doorReference != null) "door"
                            else session!!.path.waypoints.getOrNull(update.matchedIndex ?: (update.accepted.coerceAtMost(update.total - 1)))?.id
                        referenceId?.let { showComparison(route!!, it, scenes[route!!.encodingProfile],
                            "已确认" + update.accepted + "/" + update.total + " · " + (update.matchedIndex?.let { i -> "本次比对第" + (i + 1) + "点" } ?: "入口核验")) }
                        details.text = buildString {
                            append("路线：" + route?.displayName + " · 进度 " + update.accepted + "/" + update.total)
                            update.matchedIndex?.let { append("\n比对位置 " + (it + 1)) }
                            update.score?.let { append(" · 相似度 " + String.format(Locale.CHINA, "%.3f", it)) }
                            update.threshold?.let { append(" / 门槛 " + String.format(Locale.CHINA, "%.2f", it)) }
                            append("\n" + vio.description)
                            append("\n本次延迟 " + (SystemClock.elapsedRealtime() - frame.at) + "毫秒")
                            update.routeReason?.let { append("\n" + when (it) {
                                MatchReason.belowThreshold -> "本次参考画面尚未达标"
                                MatchReason.waitingMovement -> "画面可匹配，等待本段移动确认"
                                MatchReason.confirming -> "正在等待连续画面确认"
                                MatchReason.accepted -> "已确认到达本次参考位置"
                                MatchReason.invalid -> "画面或朝向数据不可用"
                                MatchReason.repeatedFrame -> "等待新的有效画面"
                            }) }

                            update.motionDetail?.let { travel ->
                                val forward = travel.forwardMeters?.let { String.format(Locale.CHINA, "%.2f 米", it) } ?: "—"
                                append("\n本段前移 " + forward + " · 新增 " + travel.newSteps + " 步 · " + travel.evidence.name)
                            }
                            update.turnDistanceMeters?.let { append("\n距转弯约 " + String.format(Locale.CHINA, "%.1f 米", it)) }
                            if (update.hypotheses.isNotEmpty()) append("\n候选权重：" + update.hypotheses.take(3).joinToString(" / ") { "区域" + (it.index + 1) + " " + String.format(Locale.CHINA, "%.0f%%", it.weight * 100) })
                            update.doorReason?.let { append(" · 入口 " + it.name + " " + update.doorConfirmations + "/2") }
                        }
                        val urgent = update.guideMode != previousGuide && update.guideMode in
                            listOf(OutdoorGuideMode.stop, OutdoorGuideMode.align, OutdoorGuideMode.turnNow, OutdoorGuideMode.entrance)
                        say(update.text, urgent)
                        previousGuide = update.guideMode
                        if (update.arrived) {
                            running = false; matchedAt = SystemClock.elapsedRealtime()
                            confirm.visibility = View.VISIBLE; action.text = "重新识别"
                        }
                    }
                }, { error ->
                    session?.interrupt(); locator?.reset()
                    say(if (collectionMode) "录制失败，草稿已保留：" + error.message
                        else if (error is ApiFailure && error.status == 422) "请停留｜画面遮挡较多或无法处理，等行人经过后再识别。"
                        else if (error is ApiFailure && error.status == 429) "图像处理忙碌，正在自动重试，请保持手机稳定。"
                        else "识别暂不可用，请暂停前进，检查视觉服务连接后重试。")
                })
            }
        }
    }

    private fun showComparison(selected: OutdoorRoute, referenceId: String, scene: SceneEncoding?, title: String) {
        if (comparison.visibility != View.VISIBLE) return
        val reference = store.reference(selected.path.id, referenceId, processed = selected.encodingProfile != "raw-v1")
        val bytes = reference?.takeIf { it.length() <= 4 * 1024 * 1024 }?.readBytes()
        val processing = if (selected.encodingProfile == "static-local-v2") "原图路线 · 行人约" + String.format(Locale.CHINA, "%.1f%%", (scene?.personRatio ?: 0.0) * 100)
            else if (selected.encodingProfile == "raw-v1") "原图兼容路线"
            else "行人处理路线 · 遮挡约" + String.format(Locale.CHINA, "%.1f%%", (scene?.personRatio ?: 0.0) * 100)
        comparison.show(scene?.image, bytes, title + "\n" + processing)
    }

    private fun currentPosition(): RoutePosition? = runCatching {
        val manager = getSystemService(Context.LOCATION_SERVICE) as android.location.LocationManager
        manager.getProviders(true).mapNotNull { provider ->
            runCatching { manager.getLastKnownLocation(provider) }.getOrNull()
        }.filter { it.hasAccuracy() && it.accuracy <= 100 &&
            (SystemClock.elapsedRealtimeNanos() - it.elapsedRealtimeNanos) / 1_000_000L in 0L..30_000L }
            .minByOrNull { it.accuracy }?.let { RoutePosition(it.latitude, it.longitude, it.accuracy) }
    }.getOrNull()

    private fun saveStartInfo() {
        File(store.draftDirectory, "start-info.json").writeText(NaviJson.gson.toJson(draftInfo))
    }
    private fun ensureDraft() {
        if (draft != null) return
        val user = prefs.session ?: error("请先登录")
        draft = RouteDraft(store.draftDirectory, DraftManifest(java.util.UUID.randomUUID().toString(),
            draftInfo.name, targetKey + "-start", targetKey + "-door", user.userId,
            prefs.connection.database.trimEnd('/'), Instant.now().toString(), featureProfile = draftInfo.featureProfile)).also { it.save() }
        saveStartInfo()
    }

    private fun newRouteDialog() {
        if (busy || !::store.isInitialized) return
        running = false; handler.removeCallbacks(tick)
        val input = EditText(this).apply { setSingleLine(true); hint = "例如：广场南口 / 北侧路口" }
        val dialog = AlertDialog.Builder(this).setTitle("新增起点和路线")
            .setMessage("已有路线会保留。请填写这条路线的起点名称，再在起点拍摄3个不同方向的画面。")
            .setView(input).setNegativeButton("取消", null).setPositiveButton("创建", null).create()
        dialog.setOnShowListener {
            dialog.getButton(AlertDialog.BUTTON_POSITIVE).setOnClickListener {
                if (input.text.toString().trim().isEmpty()) { input.error = "请填写起点名称"; return@setOnClickListener }
                draft = null; draftDoor = null; pendingDoor = null
                draftInfo = StartRecordingInfo(input.text.toString().trim(), featureProfile = "static-local-v2")
                capturePolicy.reset(); lastProcessedFrame = -1
                ensureDraft()
                File(store.draftDirectory, "door-reference.json").delete()
                sign.isEnabled = true; action.text = "开始录制"
                doorCapture.text = "采集店门与招牌"
                idleStatus()
                say("已新建" + draftInfo.name + "。请先在起点拍摄3个不同方向的画面。")
                dialog.dismiss()
            }
        }
        dialog.show()
    }

    private fun showRoutes() {
        if (busy || !::store.isInitialized) return
        running = false; handler.removeCallbacks(tick); session?.interrupt()
        startReady = null; locateMidroute = false
        val all = store.loadAll()
        if (all.isEmpty()) { say("还没有已保存路线，请先录制。"); return }
        val labels = listOf("自动识别所有起点和路线") +
            all.map { it.displayName + " · " + it.path.waypoints.size + "帧" }
        AlertDialog.Builder(this).setTitle("已有路线（" + all.size + "）")
            .setItems(labels.toTypedArray()) { _, index ->
                if (index > 0) { manageRoute(all[index - 1]); return@setItems }
                routeFilter = if (index == 0) null else all[index - 1].path.id
                route = if (index == 0) null else all[index - 1]
                session = null; locator = null
                action.text = "开始视觉导航"
                say(if (index == 0) "将自动识别当前位置并选择路线。"
                    else "已选择" + route!!.displayName + "，开始后仍需识别当前位置。")
            }.setNegativeButton("关闭", null).show()
    }

    private fun manageRoute(selected: OutdoorRoute) {
        AlertDialog.Builder(this).setTitle(selected.displayName)
            .setItems(arrayOf("使用这条路线", "删除这条路线")) { _, choice ->
                if (choice == 0) {
                    routeFilter = selected.path.id; route = selected; session = null; locator = null
                    action.text = "开始视觉导航"
                    say("已选择" + selected.displayName + "，开始后先识别起点。")
                } else AlertDialog.Builder(this).setTitle("删除这条路线？")
                    .setMessage(selected.displayName + " · " + selected.path.waypoints.size + "个参考点。其他路线保留。")
                    .setNegativeButton("取消", null).setPositiveButton("删除") { _, _ ->
                        runCatching { check(store.delete(selected.path.id)) }.fold({
                            if (route?.path?.id == selected.path.id || routeFilter == selected.path.id) {
                                route = null; routeFilter = null; session = null; locator = null
                            }
                            startReady = null; matchedAt = -1; confirm.visibility = View.GONE; comparison.clear()
                            action.text = "开始视觉导航"
                            say("已删除" + selected.displayName + "，可以重新录制。")
                            AlertDialog.Builder(this).setTitle("路线已从列表移除")
                                .setMessage("本次删除可以撤销。")
                                .setPositiveButton("撤销删除") { _, _ -> store.restore(selected.path.id); showRoutes() }
                                .setNegativeButton("完成", null).show()
                        }, { say("删除未完成，请重试。") })
                    }.show()
            }.setNegativeButton("关闭", null).show()
    }

    private fun beginCornerCapture() {
        if (!collectionMode || busy || !ready) return
        if (draft == null || draftInfo.views.size < 3) { say("请先完成起点视角采集并开始录制。"); return }
        running = false; handler.removeCallbacks(tick); action.text = "继续录制"
        AlertDialog.Builder(this).setTitle("这个拐角往哪边转？")
            .setItems(arrayOf("左转", "右转")) { _, index ->
                cornerCapture = CornerCapture(if (index == 0) Turn.left else Turn.right)
                showCornerCapture()
            }.setNegativeButton("取消", null).show()
    }
    private fun showCornerCapture() {
        val corner = cornerCapture ?: return
        val step = corner.views.size
        val instructions = listOf("保持转弯前的朝向，拍摄接近路口的画面。", "留在拐角，缓慢转向中间角度后拍摄。", "转向完成后，沿新的通道朝前拍摄。")
        AlertDialog.Builder(this).setTitle("拐角视角 " + (step + 1) + "/3")
            .setMessage(instructions[step])
            .setNegativeButton("取消采集") { _, _ -> cornerCapture = null }
            .setPositiveButton("拍摄这个视角") { _, _ ->
                val heading = sensors?.heading ?: return@setPositiveButton
                val token = generation
                val current = draft ?: return@setPositiveButton
                busy = true
                camera?.takeNavigation({ frame ->
                    val pose = camera?.vio?.observation(frame.capturedAt)?.position
                    worker.execute {
                        val result = runCatching {
                            val bytes = prepareImage(frame.upright, 720)
                            if (step < 2) {
                                val id = java.util.UUID.randomUUID().toString()
                                File(current.directory, id + ".jpg").writeBytes(bytes)
                                RawView(id, id + ".jpg", heading)
                            } else {
                                val angle = relativeHeading(corner.views.first().heading, heading)
                                require(if (corner.turn == Turn.left) angle <= -35 else angle >= 35) { "转后方向尚未到位，请再调整后拍摄" }
                                current.append(bytes, heading, corner.turn, sensors?.steps, pose, corner.views.toList())
                                null
                            }
                        }
                        runOnUiThread {
                            if (token != generation || !active || cornerCapture !== corner) return@runOnUiThread
                            busy = false
                            result.fold({ view ->
                                if (view != null) { corner.views.add(view); showCornerCapture() }
                                else {
                                    cornerCapture = null; nextTurn = null; capturePolicy.reset()
                                    say("拐角三个真实视角已保存为同一参考区域，可继续录制。")
                                    idleStatus()
                                }
                            }, { say("采集未完成：" + it.message); showCornerCapture() })
                        }
                    }
                }, { if (token == generation) { busy = false; say("拍摄未完成，请重新采集当前视角。"); showCornerCapture() } })
            }.show()
    }

    private fun captureStart() {
        if (busy || !ready || !::store.isInitialized) return
        running = false; handler.removeCallbacks(tick)
        if (draft == null) { newRouteDialog(); return }
        ensureDraft()
        if (draftInfo.views.size >= 8) { say("起点已保存8个视角，可以开始录制路线。"); return }
        val heading = sensors?.heading ?: return say("等待手机朝向，请稍后重试。")
        val position = currentPosition()
        val token = generation
        busy = true
        camera?.take({ bytes ->
            worker.execute {
                val result = runCatching { api!!.encodeScene(prepareImage(bytes, 720), draft!!.manifest.featureProfile ?: "raw-v1", preview = true) }
                runOnUiThread {
                    if (token != generation || !active) return@runOnUiThread
                    busy = false
                    result.fold({ scene ->
                        val embedding = scene.embedding
                        val duplicate = draftInfo.views.any {
                            cosine(it.embedding, embedding) >= .98 &&
                                kotlin.math.abs(relativeHeading(it.heading, heading)) < 12
                        }
                        if (duplicate) { say("这个视角已采集，请原地缓慢转动镜头，拍摄另一个方向。"); return@fold }
                        val referenceId = "start-" + (draftInfo.views.size + 1)
                        draftInfo.views.add(StartView(embedding, heading, referenceId))
                        scene.image?.let { File(store.draftDirectory, "static-" + referenceId + ".jpg").writeBytes(it) }

                        File(store.draftDirectory, "start-" + draftInfo.views.size + ".jpg").writeBytes(bytes)
                        if (draftInfo.position == null) draftInfo.position = position
                        saveStartInfo()
                        say("起点已采集" + draftInfo.views.size + "个视角。" +
                            if (draftInfo.views.size >= 3) "可以开始录制路线。" else "请换一个方向继续采集。")
                    }, { say("起点采集失败，请重试：" + it.message) })
                }
            }
        }, { if (token == generation) { busy = false; say("起点拍摄失败，请重试。") } })
    }

    private fun readNavigationSign(bytes: ByteArray, expectedSign: String): String {
        val full = BitmapFactory.decodeByteArray(bytes, 0, bytes.size) ?: return ""
        fun recognize(bitmap: Bitmap): String = runCatching {
            val task = try {
                recognizer.process(InputImage.fromBitmap(bitmap, 0))
            } catch (error: Exception) {
                bitmap.recycle()
                throw error
            }
            task.addOnCompleteListener { bitmap.recycle() }
            Tasks.await(task, 2, TimeUnit.SECONDS).text
        }.getOrDefault("")
        val upper = if (full.height > 1) {
            Bitmap.createBitmap(full, 0, 0, full.width, (full.height * .58).toInt().coerceAtLeast(1))
        } else null
        val signText = upper?.let(::recognize).orEmpty()
        if (shopSignMatch(expectedSign, signText) == SignMatch.exact) {
            full.recycle()
            return signText
        }
        return listOf(signText, recognize(full)).filter(String::isNotBlank).joinToString("\n")
    }

    /** Capture the entrance at walking height, then the sign in a separate frame. */
    private fun captureDoorReference() {
        if (!ready || busy || api == null || !::store.isInitialized) return
        if (collectionMode && draft == null) { say("请先录制路线，走到店门再采集。"); return }
        if (!collectionMode && route == null) { showRoutes(); say("请先从路线列表选择要补采的路线。"); return }
        running = false; handler.removeCallbacks(tick)
        session?.interrupt(); matchedAt = -1; confirm.visibility = View.GONE
        action.text = if (collectionMode) "继续录制" else "开始视觉导航"
        if (pendingDoor == null) {
            AlertDialog.Builder(this).setTitle("第一步：采集真实入口")
                .setMessage("请站在实际店门前，将后摄朝向可通行的门口。下一步再抬高手机拍招牌，两张照片无需同时包含门和店名。")
                .setNegativeButton("取消", null)
                .setPositiveButton("拍摄入口") { _, _ -> takeDoorPart(false) }.show()
        } else {
            AlertDialog.Builder(this).setTitle("第二步：采集店名招牌")
                .setMessage("请留在原地，将后摄缓慢上抬，使真实招牌文字清晰可见。拍摄后请核对店名。")
                .setNegativeButton("取消", null)
                .setPositiveButton("拍摄招牌") { _, _ -> takeDoorPart(true) }.show()
        }
    }

    private fun takeDoorPart(isSign: Boolean) {
        if (busy || !ready) return
        val heading = sensors?.heading
        if (heading == null || !heading.isFinite()) { say("等待手机朝向，请稍后重试。"); return }
        val token = generation
        val client = api ?: return
        busy = true; doorCapture.isEnabled = false; finishRecording.isEnabled = false
        say(if (isSign) "正在读取招牌文字……" else "正在保存店门入口画面……")
        camera?.take({ bytes ->
            worker.execute {
                val result = runCatching {
                    store.draftDirectory.mkdirs()
                    if (!isSign) {
                        val image = prepareImage(bytes, 720)
                        File(store.draftDirectory, "entrance.jpg").writeBytes(image)
                        val profile = if (collectionMode) draft!!.manifest.featureProfile ?: "raw-v1" else route!!.encodingProfile
                        val scene = client.encodeScene(image, profile, preview = true)
                        File(store.draftDirectory, "entrance-processed.jpg").writeBytes(scene.image!!)

                        ShopDoorReference(scene.embedding, heading)
                    } else {
                        File(store.draftDirectory, "sign.jpg").writeBytes(bytes)
                        val bitmap = BitmapFactory.decodeByteArray(bytes, 0, bytes.size) ?: error("无法读取照片")
                        val task = recognizer.process(InputImage.fromBitmap(bitmap, 0))
                        task.addOnCompleteListener { bitmap.recycle() }
                        val text = Tasks.await(task, 5, TimeUnit.SECONDS).text
                        checkNotNull(pendingDoor).copy(recognizedText = text)
                    }
                }
                runOnUiThread {
                    if (token != generation || !active) return@runOnUiThread
                    busy = false; doorCapture.isEnabled = true
                    finishRecording.isEnabled = (draft?.manifest?.samples?.size ?: 0) >= 3
                    result.fold({ captured ->
                        if (!isSign) {
                            pendingDoor = captured
                            doorCapture.text = "拍摄店名招牌（第二步）"
                            say("入口画面已保存。请留在原地，缓慢抬高后摄，再点“拍摄店名招牌”。")
                        } else showSignReview(captured)
                    }, {
                        say("采集未完成，请重试：" + it.message)
                    })
                }
            }
        }, {
            if (token == generation) {
                busy = false; doorCapture.isEnabled = true
                say("拍摄失败，请重新采集。")
            }
        })
    }

    private fun showSignReview(captured: ShopDoorReference) {
        val expected = storefrontName(if (collectionMode) sign.text.toString() else route!!.expectedSign)
        val input = EditText(this).apply {
            setSingleLine(true); setText(expected); hint = "只填招牌上的店名，例如：蜜雪冰城"
        }
        val content = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL; setPadding(dp(16), dp(8), dp(16), 0)
            addView(TextView(this@OutdoorShopActivity).apply {
                text = "识别到：\n" + captured.recognizedText.take(250) +
                    "\n\n请核对下方实际店名，去掉地址、括号和分店后缀。"
            })
            addView(input)
        }
        val dialog = AlertDialog.Builder(this).setTitle("核对实际招牌店名").setView(content)
            .setNegativeButton("重拍") { _, _ -> say("请重新拍摄店名招牌。") }
            .setPositiveButton("保存采集", null).create()
        dialog.setOnShowListener {
            dialog.getButton(AlertDialog.BUTTON_POSITIVE).setOnClickListener {
                val name = storefrontName(input.text.toString())
                if (normalizedShopText(name).length < 2) { input.error = "请填写至少两个字的实际店名"; return@setOnClickListener }
                if (shopSignMatch(name, captured.recognizedText) == SignMatch.none) {
                    input.error = "照片中未读到这个店名，请重拍清晰招牌或修正文字"
                    return@setOnClickListener
                }
                runCatching {
                    if (collectionMode) {
                        File(store.draftDirectory, "sign.txt").writeText(name)
                        File(store.draftDirectory, "door-reference.json").writeText(NaviJson.gson.toJson(captured))
                        draftDoor = captured; sign.setText(name)
                    } else {
                        val updated = route!!.copy(expectedSign = name, doorReference = captured)
                        store.saveReference(updated.path.id, "door", File(store.draftDirectory, "entrance.jpg").readBytes())
                        store.saveReference(updated.path.id, "door", File(store.draftDirectory, "entrance-processed.jpg").readBytes(), processed = true)
                        File(store.draftDirectory, "entrance-mask.png").takeIf { it.isFile }?.let { store.saveMask(updated.path.id, "door", it.readBytes()) }
                        store.save(updated); route = updated; session = null
                    }
                }.fold({
                    pendingDoor = null; doorCapture.text = if (collectionMode) "重新采集店门与招牌" else "补采店门与招牌"
                    say(if (collectionMode) "店门和招牌已采集，请保存路线。"
                        else "店门和招牌已更新，原路线已保留。可重新开始视觉导航。")
                    dialog.dismiss()
                }, { say("采集保存失败，请重试：" + it.message) })
            }
        }
        dialog.show()
    }

    private fun saveRoute() {
        val current = draft ?: return
        if (busy || current.manifest.samples.size < 3) return
        if (draftInfo.views.size < 3) { say("请补采至少3个起点视角。"); return }
        val door = draftDoor
        if (door == null) {
            running = false; handler.removeCallbacks(tick)
            say("请先点“采集店门与招牌”，完成入口和店名采集后再保存。")
            return
        }
        running = false; handler.removeCallbacks(tick)
        busy = true; action.isEnabled = false; finishRecording.isEnabled = false
        val token = generation
        val expectedSign = sign.text.toString().trim()
        val client = api ?: return
        val profile = Profile(prefs.session!!.userId, prefs.session!!.email, "user", null)
        say("正在生成路线特征，请保持页面打开。")
        worker.execute {
            val result = runCatching {
                val path = current.process(client, profile) { done, total ->
                    runOnUiThread { if (token == generation) details.text = "生成路线特征：" + done + "/" + total }
                }
                OutdoorRoute(targetKey = targetKey, expectedSign = storefrontName(expectedSign),
                    path = path.copy(name = draftInfo.name + " → " + target.name), doorReference = door,
                    startName = draftInfo.name, startViews = draftInfo.views.toList(), startPosition = draftInfo.position,
                    featureProfile = current.manifest.featureProfile).also { saved ->
                    current.manifest.samples.forEach { raw ->
                        File(current.directory, "mask-" + raw.id + ".png").takeIf { it.isFile }?.let { store.saveMask(saved.path.id, raw.id, it.readBytes()) }
                        raw.views.orEmpty().forEach { view ->
                            store.saveReference(saved.path.id, view.id, File(current.directory, view.filename).readBytes())
                            File(current.directory, "static-" + view.id + ".jpg").takeIf { it.isFile }?.let { store.saveReference(saved.path.id, view.id, it.readBytes(), true) }
                            File(current.directory, "mask-" + view.id + ".png").takeIf { it.isFile }?.let { store.saveMask(saved.path.id, view.id, it.readBytes()) }
                        }
                        store.saveReference(saved.path.id, raw.id, File(current.directory, raw.filename).readBytes())
                        File(current.directory, "static-" + raw.id + ".jpg").takeIf { it.isFile }?.let { image ->
                            store.saveReference(saved.path.id, raw.id, image.readBytes(), processed = true)
                        }
                    }
                    draftInfo.views.forEachIndexed { i, view ->
                        view.referenceId?.let { id ->
                            File(store.draftDirectory, "mask-" + id + ".png").takeIf { it.isFile }?.let { store.saveMask(saved.path.id, id, it.readBytes()) }
                            File(store.draftDirectory, "start-" + (i + 1) + ".jpg").takeIf { it.isFile }?.let { image -> store.saveReference(saved.path.id, id, image.readBytes()) }
                            File(store.draftDirectory, "static-" + id + ".jpg").takeIf { it.isFile }?.let { image -> store.saveReference(saved.path.id, id, image.readBytes(), processed = true) }
                        }
                    }
                    store.saveReference(saved.path.id, "door", File(store.draftDirectory, "entrance.jpg").readBytes())
                    File(store.draftDirectory, "entrance-processed.jpg").takeIf { it.isFile }?.let { image -> store.saveReference(saved.path.id, "door", image.readBytes(), processed = true) }
                    File(store.draftDirectory, "entrance-mask.png").takeIf { it.isFile }?.let { store.saveMask(saved.path.id, "door", it.readBytes()) }
                    store.save(saved)
                }
            }
            runOnUiThread {
                if (token != generation || !active) return@runOnUiThread
                busy = false; action.isEnabled = true; finishRecording.isEnabled = true
                result.fold({
                    route = it
                    action.text = "继续录制"
                    say("路线已保存，共" + it.path.waypoints.size + "个参考点。可返回室外导航开始测试。")
                }, { say("生成失败，原始画面已保留，可点击保存重试：" + it.message) })
            }
        }
    }

    private fun bindCamera() {
        val token = generation
        camera?.bindOutdoor(preview, { frame ->
            if (token == generation) latestFrame = LiveFrame(frame.bytes, frame.capturedAt, sensors?.heading, sensors?.steps ?: 0)
        }, {
            if (token == generation) { ready = true; idleStatus() }
        }, { if (token == generation) status.text = "相机无法启动，请返回重试。" })
    }
    override fun onStart() {
        super.onStart(); active = true
        if (camera == null) return
        if (ContextCompat.checkSelfPermission(this, Manifest.permission.CAMERA) == PackageManager.PERMISSION_GRANTED) {
            sensors?.start(); bindCamera()
        }
        if (ContextCompat.checkSelfPermission(this, Manifest.permission.CAMERA) != PackageManager.PERMISSION_GRANTED ||
            ContextCompat.checkSelfPermission(this, Manifest.permission.ACTIVITY_RECOGNITION) != PackageManager.PERMISSION_GRANTED)
            permission.launch(arrayOf(Manifest.permission.CAMERA, Manifest.permission.ACTIVITY_RECOGNITION))
    }
    override fun onStop() {
        startReady = null; locateMidroute = false; previousGuide = null
        cornerCapture = null
        active = false; generation++; latestFrame = null; ocrBusy = false; locator?.reset(); running = false; ready = false; busy = false; matchedAt = -1
        handler.removeCallbacks(tick); session?.interrupt()
        if (::confirm.isInitialized) confirm.visibility = View.GONE
        if (::action.isInitialized) action.text = if (collectionMode) "继续录制" else "重新开始视觉导航"
        nextTurn = null
        camera?.close(); sensors?.stop(); api?.cancel(); speech?.stop()
        super.onStop()
    }
    override fun onDestroy() {
        camera?.close(); api?.close(); speech?.close(); recognizer.close()
        worker.shutdown(); cameraWorker.shutdownNow(); ocrWorker.shutdownNow(); super.onDestroy()
    }
}
