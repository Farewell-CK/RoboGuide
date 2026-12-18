package com.seaway.guideassistant.naviindoor.data

import com.seaway.guideassistant.naviindoor.core.*
import java.io.File
import java.nio.file.Files
import java.nio.file.StandardCopyOption
import java.util.UUID

data class ShopDoorReference(val embedding: List<Double>, val heading: Double, val recognizedText: String = "")
data class StartView(val embedding: List<Double>, val heading: Double, val referenceId: String? = null)
data class RoutePosition(val latitude: Double, val longitude: Double, val accuracyMeters: Float) {
    fun valid() = latitude.isFinite() && latitude in -90.0..90.0 &&
        longitude.isFinite() && longitude in -180.0..180.0 && accuracyMeters.isFinite() && accuracyMeters in 0f..100f
}
data class OutdoorRoute(val version: Int = 1, val targetKey: String, val expectedSign: String, val path: IndoorPath,
                        val doorReference: ShopDoorReference? = null, val startName: String? = null,
                        val startViews: List<StartView>? = null, val startPosition: RoutePosition? = null, val featureProfile: String? = null) {
    val encodingProfile get() = featureProfile ?: "raw-v1"
    val displayName get() = startName?.takeIf { it.isNotBlank() } ?: "原有路线"
    fun validate() {
        require(version == 1 && targetKey.matches(Regex("[a-f0-9]{64}")))
        require(normalizedShopText(expectedSign).length >= 2) { "招牌文字至少需要两个字" }
        path.validate()
        doorReference?.let { require(usableEmbedding(it.embedding) && it.heading.isFinite()) }
        startViews?.forEach { require(usableEmbedding(it.embedding) && it.heading.isFinite()) }
        startPosition?.let { require(it.valid()) }
        require(path.waypoints.size in 3..120) { "请至少采集3个有效参考画面，最多120个" }
    }
}

/** Additive migration: the v41-v43 file is retained and read unless superseded by its route ID. */
class OutdoorRouteStore(private val base: File, private val key: String) {
    init { require(key.matches(Regex("[a-f0-9]{64}"))) }
    val draftDirectory get() = File(base, key + "-draft")
    private val routesDirectory get() = File(base, key + "-routes")
    private fun referenceDirectory(routeId: String) = File(routesDirectory,
        UUID.nameUUIDFromBytes(routeId.toByteArray()).toString() + "-images")
    @Synchronized fun saveReference(routeId: String, referenceId: String, bytes: ByteArray, processed: Boolean = false) {
        require(bytes.isNotEmpty() && bytes.size <= 4 * 1024 * 1024)
        val directory = referenceDirectory(routeId).apply { mkdirs() }
        val name = UUID.nameUUIDFromBytes(referenceId.toByteArray()).toString() + if (processed) "-static" else "-raw"
        val temporary = File(directory, name + ".tmp")
        temporary.writeBytes(bytes)
        Files.move(temporary.toPath(), File(directory, name + ".jpg").toPath(), StandardCopyOption.ATOMIC_MOVE, StandardCopyOption.REPLACE_EXISTING)
    }
    fun reference(routeId: String, referenceId: String, processed: Boolean = false): File? {
        val name = UUID.nameUUIDFromBytes(referenceId.toByteArray()).toString() + if (processed) "-static" else "-raw"
        val saved = File(referenceDirectory(routeId), name + ".jpg")
        if (saved.isFile) return saved
        // Legacy raw samples used UUID filenames in the shared draft. Never substitute another route's photo.
        if (!processed && referenceId.matches(Regex("[a-fA-F0-9-]{36}"))) {
            val legacy = File(draftDirectory, referenceId + ".jpg")
            if (legacy.isFile) return legacy
        }
        return null
    }
    fun mask(routeId: String, referenceId: String) = File(referenceDirectory(routeId), UUID.nameUUIDFromBytes(referenceId.toByteArray()).toString() + "-mask.png").takeIf { it.isFile }
    @Synchronized fun saveMask(routeId: String, referenceId: String, bytes: ByteArray) {
        require(bytes.isNotEmpty() && bytes.size <= 1024 * 1024)
        val directory = referenceDirectory(routeId).apply { mkdirs() }
        val name = UUID.nameUUIDFromBytes(referenceId.toByteArray()).toString() + "-mask"
        val temporary = File(directory, name + ".tmp"); temporary.writeBytes(bytes)
        Files.move(temporary.toPath(), File(directory, name + ".png").toPath(), StandardCopyOption.ATOMIC_MOVE, StandardCopyOption.REPLACE_EXISTING)
    }
    private val deletedFile get() = File(base, key + "-deleted.json")
    private fun deletedIds(): Set<String> = if (!deletedFile.exists()) emptySet() else
        NaviJson.gson.fromJson(deletedFile.readText(), Array<String>::class.java).toSet()
    private fun saveDeleted(ids: Set<String>) {
        base.mkdirs()
        val temporary = File(base, key + "-deleted.tmp")
        temporary.writeText(NaviJson.gson.toJson(ids))
        Files.move(temporary.toPath(), deletedFile.toPath(), StandardCopyOption.ATOMIC_MOVE, StandardCopyOption.REPLACE_EXISTING)
    }
    @Synchronized fun delete(routeId: String): Boolean {
        if (loadAll().none { it.path.id == routeId }) return false
        saveDeleted(deletedIds() + routeId)
        return true
    }
    @Synchronized fun restore(routeId: String) { saveDeleted(deletedIds() - routeId) }
    @Synchronized fun isDeleted(routeId: String) = routeId in deletedIds()
    private fun parse(file: File): OutdoorRoute? = runCatching {
        NaviJson.gson.fromJson(file.readText(), OutdoorRoute::class.java)
            .also { it.validate(); require(it.targetKey == key) }
    }.getOrNull()
    @Synchronized fun loadAll(): List<OutdoorRoute> {
        val routes = linkedMapOf<String, OutdoorRoute>()
        parse(File(base, key + ".json"))?.let { routes[it.path.id] = it }
        routesDirectory.listFiles()?.filter { it.extension == "json" }?.sortedBy { it.name }?.forEach { file ->
            parse(file)?.let { routes[it.path.id] = it }
        }
        val deleted = deletedIds()
        return routes.values.filter { it.path.id !in deleted }
    }
    fun load(): OutdoorRoute? = loadAll().firstOrNull()
    @Synchronized fun save(route: OutdoorRoute) {
        route.validate(); require(route.targetKey == key)
        // Opaque stable filename avoids treating imported IDs as paths.
        val name = UUID.nameUUIDFromBytes(route.path.id.toByteArray()).toString()
        routesDirectory.mkdirs()
        val temporary = File(routesDirectory, name + ".tmp")
        temporary.writeText(NaviJson.gson.toJson(route))
        Files.move(temporary.toPath(), File(routesDirectory, name + ".json").toPath(),
            StandardCopyOption.ATOMIC_MOVE, StandardCopyOption.REPLACE_EXISTING)
    }
}
