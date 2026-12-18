package com.seaway.guideassistant.naviindoor.data

import com.seaway.guideassistant.naviindoor.core.*
import org.junit.Assert.*
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import java.io.File

class OutdoorRouteStoreTest {
    @get:Rule val files = TemporaryFolder()
    private val key = "a".repeat(64)
    private fun route(id: String) = OutdoorRoute(targetKey = key, expectedSign = "示例商店",
        path = IndoorPath(id, id, "a", "b", (0..4).map { i ->
            Waypoint("p$i", i, List(768) { if (it == i) 1.0 else 0.0 }, 0.0)
        }), startName = id)
    @Test fun independentNewRoutesNeverOverwriteEachOther() {
        val store = OutdoorRouteStore(files.root, key)
        store.save(route("south")); store.save(route("north"))
        assertEquals(setOf("south", "north"), store.loadAll().map { it.path.id }.toSet())
        store.save(route("south").copy(expectedSign = "其他店名"))
        assertEquals(2, store.loadAll().size)
        assertEquals("其他店名", store.loadAll().single { it.path.id == "south" }.expectedSign)
    }
    @Test fun legacyFileRemainsReadableAndIsNotRewrittenOnLoad() {
        val legacy = File(files.root, "$key.json")
        val json = NaviJson.gson.toJsonTree(route("old")).asJsonObject
        json.remove("startName"); json.remove("startViews"); json.remove("startPosition")
        legacy.writeText(json.toString())
        val original = legacy.readText()
        val store = OutdoorRouteStore(files.root, key)
        assertEquals("原有路线", store.load()!!.displayName)
        store.save(route("new"))
        assertEquals(2, store.loadAll().size)
        store.save(store.loadAll().single { it.path.id == "old" }.copy(startName = "原路线补充"))
        assertEquals(2, store.loadAll().size)
        assertEquals(original, legacy.readText())
    }
    @Test fun corruptRouteDoesNotHideOthersAndStoresAreScopedByShop() {
        val store = OutdoorRouteStore(files.root, key)
        store.save(route("a")); File(files.root, "$key-routes/bad.json").writeText("{broken")
        assertEquals(1, store.loadAll().size)
        assertTrue(OutdoorRouteStore(files.root, "b".repeat(64)).loadAll().isEmpty())
    }
    @Test fun startViewsAndCoordinatesSurviveReload() {
        val r = route("a").copy(startViews = listOf(StartView(route("a").path.waypoints[0].embedding, 90.0)),
            startPosition = RoutePosition(34.0, 113.0, 15f))
        val store = OutdoorRouteStore(files.root, key)
        store.save(r)
        assertEquals(r, store.load())
    }
    @Test fun deletingOneRouteDoesNotResurrectItsLegacyCopyOrAffectOthers() {
        File(files.root, "$key.json").writeText(NaviJson.gson.toJson(route("old")))
        val store=OutdoorRouteStore(files.root,key)
        store.save(route("old"));store.save(route("other"))
        assertTrue(store.delete("old"))
        assertTrue(store.isDeleted("old"))
        assertEquals(listOf("other"),OutdoorRouteStore(files.root,key).loadAll().map { it.path.id })
        store.restore("old")
        assertEquals(setOf("old","other"),store.loadAll().map { it.path.id }.toSet())
    }
    @Test fun referenceImagesStayBoundToTheirRouteAndProcessingMode() {
        val store=OutdoorRouteStore(files.root,key)
        store.saveReference("a","p1",byteArrayOf(1))
        store.saveReference("a","p1",byteArrayOf(2),true)
        store.saveReference("b","p1",byteArrayOf(3))
        assertArrayEquals(byteArrayOf(1),store.reference("a","p1")!!.readBytes())
        assertArrayEquals(byteArrayOf(2),store.reference("a","p1",true)!!.readBytes())
        assertArrayEquals(byteArrayOf(3),store.reference("b","p1")!!.readBytes())
        assertNull(store.reference("b","p1",true))
        assertNull(store.reference("a","../../outside"))
    }
    @Test fun deletedRouteInAnotherShopDoesNotHideThisShop() {
        val store=OutdoorRouteStore(files.root,key);store.save(route("a"))
        assertFalse(OutdoorRouteStore(files.root,"b".repeat(64)).delete("a"))
        assertEquals(1,store.loadAll().size)
    }
}
