package com.seaway.guideassistant.ble

import android.annotation.SuppressLint
import android.app.Activity
import android.bluetooth.BluetoothAdapter
import android.bluetooth.BluetoothManager
import android.bluetooth.BluetoothProfile
import android.content.Context
import android.content.SharedPreferences
import android.os.Build
import android.util.Log
import com.hjq.permissions.OnPermissionCallback
import com.hjq.permissions.Permission
import com.hjq.permissions.XXPermissions
import com.moyoung.glasses.CRPBleClient
import com.moyoung.glasses.conn.CRPBleConnection
import com.moyoung.glasses.conn.CRPBleDevice
import com.moyoung.glasses.conn.listener.CRPBleConnectionStateListener
import com.moyoung.glasses.conn.listener.CRPWifiChangeListener
import com.moyoung.glasses.conn.type.CRPWifiType
import com.moyoung.glasses.scan.bean.CRPScanDevice
import com.moyoung.glasses.scan.callback.CRPScanCallback
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.launch

/**
 * 导盲眼镜 BLE 扫描/连接/电量状态的唯一持有者。
 * App 启动流程：MainActivity 登录后调用 [requestPermissionsAndScan] -> 权限通过后自动扫描 ->
 * 扫描到目标设备后自动连接 -> 连接成功后查询电量，状态通过 [connectionState]/[batteryState] 广播给 UI。
 */
object GlassesManager {

    private const val TAG = "GlassSDK"
    private const val TARGET_DEVICE_NAME = "G11M PRO"
    private const val SCAN_TIMEOUT_MS = 10000L
    private const val CONNECT_TIMEOUT_MS = 12000L
    private const val LAST_CONNECTED_ADDRESS = "last_connected_address"

    sealed class ConnectionState {
        object Idle : ConnectionState()
        object PermissionDenied : ConnectionState()
        object Scanning : ConnectionState()
        object Connecting : ConnectionState()
        object Connected : ConnectionState()
        object Disconnected : ConnectionState()
        data class Reconnecting(val attempt: Int, val maxAttempts: Int) : ConnectionState()
        data class Failed(val reason: String) : ConnectionState()
    }

    data class BatteryState(val level: Int, val charging: Boolean)

    val connectionState = MutableStateFlow<ConnectionState>(ConnectionState.Idle)
    val batteryState = MutableStateFlow<BatteryState?>(null)

    /** 眼镜直播（Wi-Fi 热点 + RTSP）地址；非空即表示直播已可拉流。画面是否渲染、电量阈值等业务判断
     * 交给调用方（如 NavigateFragment），这里只负责开关直播和广播拿到的地址。 */
    val liveUrl = MutableStateFlow<String?>(null)

    /** 手机是否已连上眼镜的直播 Wi-Fi 并完成网络绑定。地址回调（[liveUrl]）可能早于这一步，
     * 此时拉流会因为 socket 走了别的网络而一直挂起，所以播放必须两者都就绪后才能开始。 */
    val liveWifiConnected = MutableStateFlow(false)

    // 断线后按地址直连重试的间隔，用完后回落到重新扫描
    private val reconnectDelaysMs = longArrayOf(2000L, 5000L, 10000L)

    private lateinit var client: CRPBleClient
    private lateinit var preferences: SharedPreferences
    private var bleDevice: CRPBleDevice? = null
    private var connection: CRPBleConnection? = null
    private var lastConnectedAddress: String? = null
    private var reconnectAttempts = 0
    private var connectionTimeout: Job? = null
    private var manualDisconnect = false
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main)

    fun init(context: Context) {
        client = CRPBleClient.create(context)
        preferences = context.getSharedPreferences("glasses_connection", Context.MODE_PRIVATE)
    }

    fun currentConnection(): CRPBleConnection? = connection

    /** 用户在设备详情页手动断开，不触发自动重连。 */
    fun disconnect() {
        manualDisconnect = true
        bleDevice?.let { device ->
            if (device.isConnected()) device.disconnect()
        }
    }

    /** 开启眼镜直播（切到直播 Wi-Fi），地址通过 [liveUrl] 广播。幂等，未连接时忽略。 */
    fun startLiveStream() {
        val conn = connection
        Log.d(TAG, "startLiveStream: connection=$conn")
        conn?.enableWifi(CRPWifiType.LIVE)
    }

    /** 关闭眼镜直播。幂等，未连接时忽略。 */
    fun stopLiveStream() {
        Log.d(TAG, "stopLiveStream: connection=$connection")
        connection?.stopLive()
        connection?.disableWifi()
        liveUrl.value = null
        liveWifiConnected.value = false
    }

    private val wifiListener = object : CRPWifiChangeListener {
        override fun onWifiStateChange(type: CRPWifiType, state: Int) {
            if (type == CRPWifiType.LIVE) {
                if (state == CRPWifiChangeListener.STATE_SUCCESS) {
                    connection?.connectWifi()
                } else {
                    Log.e(TAG, "直播 Wi-Fi 开启失败: $state")
                }
            }
        }

        override fun onWifiConnectionStateChanged(connected: Boolean) {
            Log.d(TAG, "直播 Wi-Fi 连接状态: $connected")
            liveWifiConnected.value = connected
        }

        override fun onLiveUrlChanged(url: String) {
            Log.d(TAG, "直播地址: $url")
            liveUrl.value = url
        }
    }

    private fun requiredPermissions(): Array<String> =
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
            arrayOf(Permission.BLUETOOTH_SCAN, Permission.BLUETOOTH_CONNECT)
        } else {
            arrayOf(Permission.ACCESS_FINE_LOCATION)
        }

    /** 供 App 启动时自动调用，也供权限被拒绝后的手动重试按钮调用。 */
    fun requestPermissionsAndScan(activity: Activity, requestPermission: Boolean = true) {
        when (connectionState.value) {
            ConnectionState.Connected, ConnectionState.Connecting, ConnectionState.Scanning,
            is ConnectionState.Reconnecting -> return
            else -> Unit
        }
        val permissions = requiredPermissions()
        if (XXPermissions.isGranted(activity, *permissions)) {
            connectKnownOrScan(activity)
            return
        }
        if (!requestPermission) {
            connectionState.value = ConnectionState.PermissionDenied
            return
        }
        XXPermissions.with(activity)
            .permission(*permissions)
            .request(object : OnPermissionCallback {
                override fun onGranted(permissions: MutableList<String>?, all: Boolean) {
                    if (all) connectKnownOrScan(activity) else connectionState.value = ConnectionState.PermissionDenied
                }

                override fun onDenied(permissions: MutableList<String>?, never: Boolean) {
                    connectionState.value = ConnectionState.PermissionDenied
                }
            })
    }

    @SuppressLint("MissingPermission") // Called only after the app has Bluetooth permissions.
    private fun connectKnownOrScan(context: Context) {
        val manager = context.getSystemService(BluetoothManager::class.java)
        val adapter = manager?.adapter
        if (adapter?.isEnabled != true) {
            connectionState.value = ConnectionState.Failed("手机蓝牙未开启")
            return
        }
        val saved = preferences.getString(LAST_CONNECTED_ADDRESS, null)
            ?.takeIf(BluetoothAdapter::checkBluetoothAddress)
        val systemKnown = (manager.getConnectedDevices(BluetoothProfile.GATT) + adapter.bondedDevices)
            .filter { TARGET_DEVICE_NAME.equals(it.name?.trim(), ignoreCase = true) }
            .distinctBy { it.address }
            .singleOrNull()?.address
        val address = lastConnectedAddress ?: saved ?: systemKnown
        manualDisconnect = false
        reconnectAttempts = 0
        if (address == null) {
            startScan()
        } else {
            Log.d(TAG, "Opening G11M PRO control connection by known address")
            connect(address, scanOnFailure = true)
        }
    }

    private fun startScan() {
        connectionState.value = ConnectionState.Scanning
        client.scanDevice(object : CRPScanCallback {
            @SuppressLint("MissingPermission")
            override fun onScanning(device: CRPScanDevice) {
                val name = device.device.name
                Log.d(TAG, "Found: $name [${device.device.address}] RSSI: ${device.rssi}")
                if (connectionState.value == ConnectionState.Scanning &&
                    TARGET_DEVICE_NAME.equals(name?.trim(), ignoreCase = true)) {
                    connect(device.device.address)
                    client.cancelScan()
                }
            }

            override fun onScanComplete(results: List<CRPScanDevice>) {
                Log.d(TAG, "Scan complete, found ${results.size} devices")
                if (connectionState.value == ConnectionState.Scanning) {
                    val reason = if (lastConnectedAddress == null) "未找到眼镜设备"
                        else "眼镜直播控制连接失败，轻触重试"
                    connectionState.value = ConnectionState.Failed(reason)
                }
            }
        }, SCAN_TIMEOUT_MS)
    }

    private fun connect(address: String, scanOnFailure: Boolean = false) {
        lastConnectedAddress = address
        connectionState.value = ConnectionState.Connecting
        establishConnection(address, scanOnFailure)
    }

    /** 断线后按已知地址直接重连，不重新走扫描；重试次数用完后回落到重新扫描。 */
    private fun scheduleReconnect() {
        val address = lastConnectedAddress ?: return
        if (reconnectAttempts >= reconnectDelaysMs.size) {
            Log.d(TAG, "Reconnect attempts exhausted, fallback to re-scan")
            reconnectAttempts = 0
            startScan()
            return
        }
        val delayMs = reconnectDelaysMs[reconnectAttempts]
        reconnectAttempts++
        connectionState.value = ConnectionState.Reconnecting(reconnectAttempts, reconnectDelaysMs.size)
        scope.launch {
            delay(delayMs)
            establishConnection(address)
        }
    }

    private fun establishConnection(address: String, scanOnFailure: Boolean = false) {
        val device = client.getBleDevice(address)
        bleDevice = device
        // The glasses SDK opens GATT when preparing this connection.
        val conn = device.connect()
        connection = conn
        connectionTimeout?.cancel()
        connectionTimeout = scope.launch {
            delay(CONNECT_TIMEOUT_MS)
            if (connection === conn) {
                Log.w(TAG, "G11M PRO control connection timed out")
                connection = null
                device.disconnect()
                handleConnectionLoss(scanOnFailure)
            }
        }
        conn.setConnectionStateListener(CRPBleConnectionStateListener { newState ->
            scope.launch {
                if (connection !== conn) return@launch
                when (newState) {
                    CRPBleConnectionStateListener.STATE_CONNECTED -> {
                        connectionTimeout?.cancel()
                        Log.d(TAG, "Connected!")
                        reconnectAttempts = 0
                        preferences.edit().putString(LAST_CONNECTED_ADDRESS, address).apply()
                        connectionState.value = ConnectionState.Connected
                        conn.setBatteryListener { info ->
                            Log.d(TAG, "Level: ${info.lvl}%, Charging: ${info.charging}")
                            batteryState.value = BatteryState(info.lvl, info.charging)
                        }
                        conn.setWifiListener(wifiListener)
                        conn.queryBattery()
                        conn.syncTime()
                    }

                    CRPBleConnectionStateListener.STATE_DISCONNECTED -> {
                        Log.d(TAG, "Disconnected!")
                        val firstAttempt = connectionState.value != ConnectionState.Connected
                        connectionTimeout?.cancel()
                        connection = null
                        handleConnectionLoss(scanOnFailure && firstAttempt)
                    }
                }
            }
        })
    }

    private fun handleConnectionLoss(scanOnFailure: Boolean) {
        batteryState.value = null
        liveUrl.value = null
        liveWifiConnected.value = false
        connectionState.value = ConnectionState.Disconnected
        if (manualDisconnect) {
            manualDisconnect = false
        } else if (scanOnFailure) {
            startScan()
        } else {
            scheduleReconnect()
        }
    }
}
