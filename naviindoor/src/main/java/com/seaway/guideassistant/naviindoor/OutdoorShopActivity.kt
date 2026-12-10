package com.seaway.guideassistant.naviindoor

import android.Manifest
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.graphics.Color
import android.os.Bundle
import android.os.SystemClock
import android.view.View
import android.widget.Button
import android.widget.LinearLayout
import android.widget.TextView
import androidx.activity.result.contract.ActivityResultContracts
import androidx.appcompat.app.AppCompatActivity
import androidx.camera.view.PreviewView
import androidx.core.content.ContextCompat
import com.google.gson.reflect.TypeToken
import com.seaway.guideassistant.naviindoor.core.OutdoorShopMatcher
import com.seaway.guideassistant.naviindoor.core.OutdoorShopTarget
import com.seaway.guideassistant.naviindoor.core.usableEmbedding
import com.seaway.guideassistant.naviindoor.data.ApiFailure
import com.seaway.guideassistant.naviindoor.data.NaviApi
import com.seaway.guideassistant.naviindoor.data.NaviJson
import com.seaway.guideassistant.naviindoor.data.NaviPreferences
import com.seaway.guideassistant.naviindoor.runtime.NaviCamera
import com.seaway.guideassistant.naviindoor.runtime.NaviSpeech
import java.util.Locale
import java.util.concurrent.Executors

class OutdoorShopActivity : AppCompatActivity() {
    companion object {
        const val RESULT_TARGET_KEY = "shop_target_key"
        fun intent(context: Context, target: OutdoorShopTarget, collect: Boolean): Intent =
            Intent(context, OutdoorShopActivity::class.java)
                .putExtra("name", target.name).putExtra("address", target.address)
                .putExtra("latitude", target.latitude).putExtra("longitude", target.longitude)
                .putExtra("collect", collect)
    }

    private val worker = Executors.newSingleThreadExecutor()
    private var camera: NaviCamera? = null
    private var api: NaviApi? = null
    private var speech: NaviSpeech? = null
    private var matcher: OutdoorShopMatcher? = null
    private lateinit var preview: PreviewView
    private lateinit var status: TextView
    private lateinit var capture: Button
    private lateinit var confirm: Button
    private lateinit var targetKey: String
    private var references = emptyList<List<Double>>()
    private var collectionMode = false
    private var ready = false
    private var busy = false
    private var generation = 0
    private var matchedAt = -1L

    private val permission = registerForActivityResult(ActivityResultContracts.RequestPermission()) { granted ->
        if (granted && !isFinishing && camera != null) bindCamera()
        else if (::status.isInitialized) status.text = "需要相机权限才能采集或确认店门。"
    }

    private fun dp(n: Int) = (n * resources.displayMetrics.density).toInt()
    private fun localStore() = getSharedPreferences("navi_outdoor_shop_demo", Context.MODE_PRIVATE)

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val target = runCatching {
            OutdoorShopTarget(intent.getStringExtra("name").orEmpty(), intent.getStringExtra("address").orEmpty(),
                intent.getDoubleExtra("latitude", Double.NaN), intent.getDoubleExtra("longitude", Double.NaN))
        }.getOrNull()
        if (target == null) { finish(); return }
        collectionMode = intent.getBooleanExtra("collect", false)
        val prefs = NaviPreferences(this)
        val root = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(dp(16), dp(12), dp(16), dp(12))
            setBackgroundColor(Color.WHITE)
        }
        fun label(text: String, size: Float) = TextView(this).apply {
            this.text = text
            textSize = size
            setTextColor(Color.BLACK)
            setPadding(0, dp(6), 0, dp(6))
            root.addView(this, LinearLayout.LayoutParams(-1, -2))
        }
        label(if (collectionMode) "采集店铺参考" else "DINOv2 店门确认", 22f)
        label(target.name + "\n" + target.address, 17f)
        status = label("正在准备……", 16f).apply {
            accessibilityLiveRegion = View.ACCESSIBILITY_LIVE_REGION_POLITE
        }
        preview = PreviewView(this)
        root.addView(preview, LinearLayout.LayoutParams(-1, 0, 1f))
        capture = Button(this).apply {
            text = if (collectionMode) "拍摄并保存参考特征" else "拍摄当前店门并匹配"
            isEnabled = false
            setOnClickListener { take() }
            root.addView(this, LinearLayout.LayoutParams(-1, -2))
        }
        confirm = Button(this).apply {
            text = "确认已找到目标店铺"
            visibility = View.GONE
            setOnClickListener {
                if (matchedAt < 0 || SystemClock.elapsedRealtime() - matchedAt > 20_000L) {
                    matcher?.reset()
                    matchedAt = -1
                    visibility = View.GONE
                    status.text = "视觉结果已过期，请重新匹配。"
                } else {
                    setResult(RESULT_OK, Intent().putExtra(RESULT_TARGET_KEY, targetKey))
                    finish()
                }
            }
            root.addView(this, LinearLayout.LayoutParams(-1, -2))
        }
        root.addView(Button(this).apply {
            text = "返回室外导航"
            setOnClickListener { finish() }
        })
        setContentView(root)
        val accountId = prefs.session?.userId
        if (accountId.isNullOrBlank() || runCatching { prefs.connection.validate() }.isFailure) {
            status.text = "请先进入 NAVI，配置服务并登录账号，再返回使用店铺确认。"
            return
        }
        targetKey = target.storageKey(accountId, prefs.connection.database)
        val vectorType = object : TypeToken<List<List<Double>>>() {}.type
        references = runCatching {
            (NaviJson.gson.fromJson<List<List<Double>>>(localStore().getString(targetKey, "[]"), vectorType)
                ?: emptyList()).filter(::usableEmbedding).takeLast(OutdoorShopMatcher.MAX_REFERENCES)
        }.getOrDefault(emptyList())
        matcher = OutdoorShopMatcher(references)
        api = NaviApi(prefs.connection, prefs)
        speech = NaviSpeech(this) {}.apply { enabled = prefs.voice }
        camera = NaviCamera(this, this, worker)
        refreshStatus()
    }

    private fun refreshStatus() {
        if (collectionMode) {
            status.text = "本机参考 " + references.size + "/" + OutdoorShopMatcher.MAX_REFERENCES +
                " 张。请在店门前采集至少3个不同视角。"
        } else if (references.size < OutdoorShopMatcher.REQUIRED_REFERENCES) {
            status.text = "本机缺少该店铺的参考特征。请先从搜索列表采集店铺参考。"
        } else {
            status.text = "请在安全的停留位置对准店门，连续拍摄两张不同画面进行匹配。"
        }
        capture.isEnabled = ready && !busy &&
            (collectionMode || references.size >= OutdoorShopMatcher.REQUIRED_REFERENCES)
    }

    override fun onStart() {
        super.onStart()
        if (camera == null) return
        if (ContextCompat.checkSelfPermission(this, Manifest.permission.CAMERA) == PackageManager.PERMISSION_GRANTED) bindCamera()
        else permission.launch(Manifest.permission.CAMERA)
    }

    private fun bindCamera() {
        val ownedGeneration = generation
        camera?.bind(preview, {
            if (ownedGeneration == generation) { ready = true; refreshStatus() }
        }, {
            if (ownedGeneration == generation) status.text = "相机无法启动，请返回重试。"
        })
    }

    private fun take() {
        val client = api ?: return
        val cam = camera ?: return
        if (!ready || busy) return
        busy = true
        matchedAt = -1L
        capture.isEnabled = false
        confirm.visibility = View.GONE
        status.text = "正在拍摄并请求 DINOv2 特征……"
        val ownedGeneration = generation
        val capturedAt = SystemClock.elapsedRealtime()
        cam.take({ bytes ->
            if (ownedGeneration != generation || isFinishing) return@take
            worker.execute {
                val result = runCatching { client.encode(prepareImage(bytes, 720)) }
                runOnUiThread {
                    if (ownedGeneration != generation || isFinishing) return@runOnUiThread
                    busy = false
                    capture.isEnabled = true
                    result.fold({ vector ->
                        if (collectionMode) {
                            val updated = (references + listOf(vector)).takeLast(OutdoorShopMatcher.MAX_REFERENCES)
                            if (localStore().edit().putString(targetKey, NaviJson.gson.toJson(updated)).commit()) {
                                references = updated
                                refreshStatus()
                                speech?.speak("参考特征已保存", force = true)
                            } else status.text = "参考特征保存失败，请重试。"
                        } else if (SystemClock.elapsedRealtime() - capturedAt > OutdoorShopMatcher.MAX_GAP_MS) {
                            matcher?.reset()
                            status.text = "画面结果已过期，请重新拍摄。"
                        } else {
                            val match = matcher!!.observe(vector, capturedAt)
                            val score = match.score?.let { String.format(Locale.CHINA, "%.3f", it) } ?: "无有效特征"
                            status.text = "视觉相似度 " + score + "\n连续匹配 " + match.consecutive + "/" +
                                OutdoorShopMatcher.REQUIRED_MATCHES +
                                if (match.matched) "\n视觉匹配通过，请核对实际店面后确认。" else "\n请调整镜头后重新拍摄。"
                            if (match.matched) {
                                matchedAt = SystemClock.elapsedRealtime()
                                confirm.visibility = View.VISIBLE
                                speech?.speak("视觉匹配通过，请核对店面后确认", force = true)
                            } else speech?.speak("请继续拍摄店门", force = true)
                        }
                    }, { error ->
                        matcher?.reset()
                        val detail = if (error is ApiFailure) "（HTTP " + error.status + "）" else ""
                        status.text = "视觉服务请求失败" + detail + "，请检查 NAVI 连接后重试。"
                    })
                }
            }
        }, {
            if (ownedGeneration == generation) {
                busy = false
                capture.isEnabled = true
                matcher?.reset()
                status.text = "拍摄失败，请重新拍摄。"
            }
        })
    }

    override fun onStop() {
        generation++
        ready = false
        busy = false
        matchedAt = -1
        matcher?.reset()
        if (::confirm.isInitialized) confirm.visibility = View.GONE
        camera?.close()
        api?.cancel()
        speech?.stop()
        super.onStop()
    }

    override fun onDestroy() {
        camera?.close()
        api?.close()
        speech?.close()
        worker.shutdownNow()
        super.onDestroy()
    }
}
