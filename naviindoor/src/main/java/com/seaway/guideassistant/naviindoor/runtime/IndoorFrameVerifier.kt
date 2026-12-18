package com.seaway.guideassistant.naviindoor.runtime
import com.seaway.guideassistant.naviindoor.core.*
import com.seaway.guideassistant.naviindoor.data.*
import java.io.File

data class IndoorVerification(val local: Map<Int, GeometryEvidence>, val images: Map<String, ByteArray>,
                             val preparationPerformed: Boolean = false, val preparationMs: Long = 0,
                             val geometryMs: Long = 0, val referenceCount: Int = 0)
data class IndoorLocationVerification(val local: Map<String, GeometryEvidence>, val preparationPerformed: Boolean,
                                      val preparationMs: Long, val geometryMs: Long, val referenceCount: Int)
/** Worker-thread owned: bounded downloads and cached masks keep repeated comparisons off the network. */
class IndoorFrameVerifier(private val base: File, private val geometry: GeometryMatcher = LocalGeometryVerifier()): AutoCloseable {
    private val stores = linkedMapOf<String, IndoorReferenceStore>()
    private val missing = mutableSetOf<String>()
    private val aliases = mutableMapOf<String, String>()
    private data class Request(val index: Int, val view: WaypointView)
    private class Budget(var photos: Int = 2, var masks: Int = 2)
    private fun store(api: NaviApi, user: Profile): IndoorReferenceStore {
        val key = api.connection.database.trimEnd('/') + "\n" + user.id
        return stores.getOrPut(key) { IndoorReferenceStore(base, api.connection.database, user.id) }
    }
    private fun absent(error: Throwable) = error is ApiFailure && (error.status == 404 ||
        error.status == 400 && error.message.orEmpty().contains("Object not found", true))
    private fun load(api: NaviApi, store: IndoorReferenceStore, id: String, budget: Budget, active: () -> Unit = {}): Pair<ByteArray?, ByteArray?> {
        val key = store.namespace + "/" + id
        var image = store.read(id)
        if (image == null && key !in missing && budget.photos > 0) {
            budget.photos--; active()
            try { image = api.referenceImage(id, preparing = true); store.save(id, image) }
            catch (error: Exception) {
                if (!absent(error)) throw error
                val alias = aliases[key]
                if (alias == null) missing.add(key) else try { active(); image = api.referenceImage(alias, preparing = true); store.save(id, image) }
                catch (other: Exception) { if (absent(other)) missing.add(key) else throw other }
            }
        }
        if (image != null) missing.remove(key)
        var mask = store.read(id, true)
        if (image != null && mask == null && budget.masks > 0) {
            budget.masks--; active()
            mask = api.encodeScene(image, "raw-v1", geometry = true, recording = true).mask!!
            store.save(id, mask, true)
        }
        return image to mask
    }
    fun prepare(api: NaviApi, user: Profile, draftRoot: File, path: IndoorPath) {
        val store = store(api, user)
        val views = path.waypoints.flatMap { listOf(WaypointView(it.id, it.embedding, it.heading)) + it.views.orEmpty() }
        store.importDrafts(draftRoot, api.connection.database, user.id, views.map { it.id }.toSet())
        val first = path.waypoints.take(2).flatMap { listOf(it.id) + it.views.orEmpty().map { v -> v.id } }.take(4)
        val budget = Budget(4, 4)
        val ready = first.mapNotNull { id ->
            val (bytes, mask) = load(api, store, id, budget)
            if (bytes == null || mask == null) null else LocalGeometryVerifier.Reference(store.namespace + "/" + id, bytes, mask)
        }
        if (ready.isNotEmpty()) geometry.prepare(ready)
    }
    private fun verify(api: NaviApi, user: Profile, image: ByteArray, mask: ByteArray?, requests: List<Request>,
                       active: () -> Unit = {}, preparing: (Int, Int) -> Unit = { _, _ -> },
                       separatePreparation: Boolean = true): IndoorVerification {
        require(mask != null) { "缺少当前画面的行人排除遮罩" }
        val started = System.nanoTime()
        val store = store(api, user); val budget = Budget(requests.size, requests.size); val images = linkedMapOf<String, ByteArray>()
        val results = linkedMapOf<String, GeometryEvidence>()
        var prepared = false
        val references = requests.mapIndexedNotNull { index, request ->
            active()
            val id = request.view.id; val key = store.namespace + "/" + id
            val needs = key !in missing && (store.read(id) == null || store.read(id, true) == null || !geometry.isPrepared(key))
            if (needs) { prepared = true; preparing(index, requests.size) }
            val (bytes, excluded) = load(api, store, id, budget, active)
            if (bytes != null) images[id] = bytes
            if (bytes == null || excluded == null) {
                results[id] = GeometryEvidence(if (key in missing) GeometryState.missing else GeometryState.insufficient, referenceId = id)
                null
            } else LocalGeometryVerifier.Reference(key, bytes, excluded).also {
                if (needs) { geometry.prepare(listOf(it)); preparing(index + 1, requests.size) }
            }
        }.distinctBy { it.id }
        val preparationMs = (System.nanoTime() - started) / 1_000_000
        // Reference preparation never provides a position fix for the already captured image. Retake after it finishes.
        if (prepared && separatePreparation) return IndoorVerification(emptyMap(), images, true, preparationMs, referenceCount = requests.size)
        val geometryStarted = System.nanoTime()
        if (references.isNotEmpty()) geometry.verify(image, mask, references).forEach { (key, value) ->
            val id = key.substringAfter('/'); results[id] = value.copy(referenceId = id)
        }
        val local = requests.groupBy { it.index }.mapValues { (_, group) ->
            group.mapNotNull { results[it.view.id] }.maxByOrNull {
                if (it.reliable) 2 + it.strength else if (it.state == GeometryState.missing) -1.0 else 0.0
            } ?: GeometryEvidence(GeometryState.insufficient)
        }
        return IndoorVerification(local, images, preparationMs = if (prepared) preparationMs else 0, geometryMs = (System.nanoTime() - geometryStarted) / 1_000_000, referenceCount = requests.size)
    }
    fun route(api: NaviApi, user: Profile, path: IndoorPath, candidates: List<Int>, image: ByteArray,
              scene: SceneEncoding, heading: Double, active: () -> Unit = {}): IndoorVerification {
        val requests = candidates.flatMap { index ->
            val point = path.waypoints[index]
            (listOf(WaypointView(point.id, point.embedding, point.heading)) + point.views.orEmpty())
                .filter { kotlin.math.abs(relativeHeading(heading, it.heading)) <= 45 }
                .sortedByDescending { cosine(scene.embedding, it.embedding) }.take(2).map { Request(index, it) }
        }.take(7)
        return verify(api, user, image, scene.mask, requests, active, separatePreparation = false)
    }
    fun prepareLocations(api: NaviApi, user: Profile, draftRoot: File, references: List<LocationReference>) {
        val store = store(api, user)
        store.importDrafts(draftRoot, api.connection.database, user.id, references.map { it.id }.toSet())
    }
    fun locations(api: NaviApi, user: Profile, references: List<LocationReference>, image: ByteArray,
                  scene: SceneEncoding, active: () -> Unit = {}, preparing: (Int, Int) -> Unit = { _, _ -> }): IndoorLocationVerification {
        val store = store(api, user)
        references.forEach { aliases[store.namespace + "/" + it.id] = it.nodeId }
        val ranked = references.filter { cosine(scene.embedding, it.embedding) >= .60 }.sortedByDescending { cosine(scene.embedding, it.embedding) }
            .groupBy { it.nodeId }.values.take(3).flatMap { it.take(2) }
        val checked = verify(api, user, image, scene.mask, ranked.mapIndexed { index, ref ->
            Request(index, WaypointView(ref.id, ref.embedding, 0.0))
        }, active, preparing)
        return IndoorLocationVerification(ranked.mapIndexedNotNull { index, ref -> checked.local[index]?.let { ref.id to it } }.toMap(),
            checked.preparationPerformed, checked.preparationMs, checked.geometryMs, checked.referenceCount)
    }
    override fun close() { geometry.close(); stores.clear(); missing.clear(); aliases.clear() }
}
