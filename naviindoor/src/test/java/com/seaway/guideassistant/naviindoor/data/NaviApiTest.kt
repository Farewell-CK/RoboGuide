package com.seaway.guideassistant.naviindoor.data

import com.google.gson.JsonParser
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.junit.*
import org.junit.Assert.*
import java.time.Instant
import java.util.concurrent.*

class NaviApiTest {
    private lateinit var server: MockWebServer
    private lateinit var api: NaviApi
    private lateinit var store: SessionStore
    private fun vector() = List(768) { if(it == 0) 1.0 else 0.0 }
    @Before fun prepare() {
        server = MockWebServer(); server.start()
        store = object: SessionStore { override var session: AuthSession? = AuthSession("access", "refresh", Instant.now().epochSecond + 3600, "user", "test@example.invalid") }
        api = NaviApi(Connection(server.url("/").toString(),server.url("/").toString(),"public-test"),store)
    }
    @After fun close() { api.close(); server.shutdown() }
    private fun enqueue(body: String, status: Int = 200) { server.enqueue(MockResponse().setResponseCode(status).setBody(body)) }
    @Test fun stationaryStartupRequestsHaveTheirOwnDeadline(){
        server.enqueue(MockResponse().setBody(NaviJson.gson.toJson(mapOf("embedding" to vector(),"profile" to "raw-v1",
            "person_processing" to true,"person_ratio" to .1,"mask_base64" to "AQID","geometry_mask_profile" to "person-exclusion-v1")))
            .setBodyDelay(3500,TimeUnit.MILLISECONDS))
        assertEquals(768,api.encodeScene(byteArrayOf(1),"raw-v1",geometry=true,localization=true).embedding.size)
        assertEquals("/encode/navigation",server.takeRequest().path)
    }
    @Test fun offlineExtractionCanWaitLongerThanTheLiveFrameDeadline(){
        server.enqueue(MockResponse().setBody(NaviJson.gson.toJson(mapOf("embedding" to vector(),"profile" to "static-local-v2",
            "person_processing" to true,"person_ratio" to .1,"mask_base64" to "AQID","geometry_mask_profile" to "person-exclusion-v1")))
            .setBodyDelay(3500,TimeUnit.MILLISECONDS))
        val result=api.encodeScene(byteArrayOf(1),"static-local-v2",geometry=true,recording=true)
        assertEquals(768,result.embedding.size);assertEquals("/encode/preprocessed",server.takeRequest().path)
    }
    @Test fun processedSceneUsesTheExistingPhoneEndpointAndValidatesItsProfile() {
        enqueue(NaviJson.gson.toJson(mapOf("embedding" to vector(),"profile" to "person-fill-v1","person_processing" to true,
            "person_ratio" to .12,"image_base64" to "AQID")))
        val result=api.encodeScene(byteArrayOf(1),"person-fill-v1",true)
        assertEquals(.12,result.personRatio,1e-9);assertArrayEquals(byteArrayOf(1,2,3),result.image)
        val request=server.takeRequest();assertEquals("/encode/navigation",request.path)
        assertTrue(request.body.readUtf8().contains("person-fill-v1"))
    }
    @Test fun staticGeometryAcceptsCrowdsAndReturnsAnExclusionMask() {
        enqueue(NaviJson.gson.toJson(mapOf("embedding" to vector(),"profile" to "static-local-v2","person_processing" to true,
            "person_ratio" to .82,"image_base64" to "AQID","mask_base64" to "BAU=","geometry_mask_profile" to "person-exclusion-v1")))
        val result=api.encodeScene(byteArrayOf(1),"static-local-v2",true,true)
        assertEquals(.82,result.personRatio,1e-9);assertArrayEquals(byteArrayOf(4,5),result.mask)
        val request=server.takeRequest();assertEquals("/encode/navigation",request.path)
        val body=request.body.readUtf8();assertTrue(body.contains("name=\"geometry\""));assertTrue(body.contains("static-local-v2"))
    }
    @Test fun requestedGeometryCannotSilentlyLoseItsMask() {
        enqueue(NaviJson.gson.toJson(mapOf("embedding" to vector(),"profile" to "static-local-v2","person_processing" to true,"person_ratio" to .2)))
        assertThrows(Exception::class.java){api.encodeScene(byteArrayOf(1),"static-local-v2",geometry=true)}
    }
    @Test fun oldRawFeaturesCanRequestGeometryWithoutChangingTheirProfile() {
        enqueue(NaviJson.gson.toJson(mapOf("embedding" to vector(),"profile" to "raw-v1","person_processing" to true,
            "person_ratio" to .2,"mask_base64" to "BAU=","geometry_mask_profile" to "person-exclusion-v1")))
        assertEquals(vector(),api.encodeScene(byteArrayOf(1),"raw-v1",geometry=true).embedding)
        assertTrue(server.takeRequest().body.readUtf8().contains("raw-v1"))
    }
    @Test fun rawResponseCannotMasqueradeAsPersonProcessedFeatures() {
        enqueue(NaviJson.gson.toJson(mapOf("embedding" to vector())))
        assertThrows(IllegalArgumentException::class.java) { api.encodeScene(byteArrayOf(1),"person-fill-v1") }
    }
    @Test fun crowdedFrameFailureIsReportedWithoutRawFallback() {
        enqueue("""{"detail":"行人遮挡过多，请稍候"}""",422)
        val error=assertThrows(ApiFailure::class.java) { api.encodeScene(byteArrayOf(1),"person-fill-v1") }
        assertTrue(error.message!!.contains("行人遮挡过多"));assertEquals(1,server.requestCount)
    }
    @Test fun regionSideViewsPersistThroughTheExistingWaypointColumn(){
        val views=listOf(com.seaway.guideassistant.naviindoor.core.WaypointView("before",vector(),0.0))
        val point=com.seaway.guideassistant.naviindoor.core.Waypoint("p0",0,vector(),90.0,com.seaway.guideassistant.naviindoor.core.Turn.right,description="拐角",views=views)
        val path=com.seaway.guideassistant.naviindoor.core.IndoorPath("r","r","a","b",listOf(point,point.copy(id="p1",sequence=1,views=null)))
        enqueue("{}");enqueue("{}");enqueue("""[{"sequence_number":0},{"sequence_number":1}]""")
        api.savePath(path,Profile("u","e","admin",null));server.takeRequest()
        val row=JsonParser.parseString(server.takeRequest().body.readUtf8()).asJsonArray[0].asJsonObject
        val restored=NaviJson.waypoint(row)
        assertEquals(views,restored.views);assertEquals("拐角",restored.description)
        assertEquals(point.embedding,restored.embedding);assertEquals(point.heading,restored.heading,0.0)
        assertFalse(row.has("views"))
    }
    @Test fun plainLegacyDescriptionsKeepTheirOriginalMeaning(){
        val old=WaypointMetadata.decode("电梯门口")
        assertEquals("电梯门口",old.description);assertNull(old.views)
    }
    @Test fun existingWaypointDistanceFieldSupportsVioAndOldNullValues() {
        val row=JsonParser.parseString("""{"id":"p","sequence_number":1,"heading":0,"distance_from_previous":1.25}""").asJsonObject
        row.add("embedding",NaviJson.gson.toJsonTree(vector()))
        assertEquals(1.25,NaviJson.waypoint(row).distanceFromPrevious!!,1e-9)
        row.remove("distance_from_previous")
        assertNull(NaviJson.waypoint(row).distanceFromPrevious)
    }
    @Test fun loginUsesPasswordGrantAndSavesSession() {
        enqueue("""{"access_token":"new-access","refresh_token":"new-refresh","expires_in":3600,"user":{"id":"u1","email":"a@example.invalid"}}""")
        api.signIn("a@example.invalid", "test-password")
        val request=server.takeRequest(); assertTrue(request.path!!.contains("grant_type=password")); assertEquals("public-test",request.getHeader("apikey"))
        assertEquals("u1",store.session!!.userId)
    }
    @Test fun signupWithoutSessionDoesNotPretendLoginSucceeded() { enqueue("""{"id":"u1","email":"a@example.invalid"}"""); assertFalse(api.signUp("a@example.invalid","password")) }
    @Test fun signupCannotChooseAdminMetadata() { enqueue("{}"); api.signUp("a@example.invalid","password"); val text=server.takeRequest().body.readUtf8(); assertTrue(text.contains("\"role\":\"user\"")); assertFalse(text.contains("admin")) }
    @Test fun registerErrorsRetainHttpStatus() {
        enqueue("""{"msg":"Email rate limit exceeded"}""",429)
        val e=assertThrows(ApiFailure::class.java) { api.signUp("a@example.invalid","password") }
        assertEquals(429,e.status); assertTrue(e.message!!.contains("rate limit"))
    }
    @Test fun featureMultipartUsesExistingNavigationEndpoint() {
        enqueue(NaviJson.gson.toJson(mapOf("embedding" to vector())))
        assertEquals(768,api.encode(byteArrayOf(1,2,3)).size)
        val request=server.takeRequest(); assertEquals("/encode/navigation",request.path); assertTrue(request.body.readUtf8().contains("name=\"image\""))
    }
    @Test fun recordingUsesExistingRecordingEndpoint() { enqueue(NaviJson.gson.toJson(mapOf("embedding" to vector()))); api.encode(byteArrayOf(1),true); assertEquals("/encode/preprocessed",server.takeRequest().path) }
    @Test fun invalidFeaturesFailInsteadOfReturningZeroVector() { enqueue("""{"embedding":[0,0,0]}"""); assertThrows(IllegalArgumentException::class.java) { api.encode(byteArrayOf(1)) } }
    @Test fun legacyNumericArrayStringsAreAccepted() { val arr=NaviJson.gson.toJsonTree(vector()); assertEquals(vector(),NaviJson.vector(arr)); assertEquals(vector(),NaviJson.vector(NaviJson.gson.toJsonTree(arr.toString()))) }
    @Test fun mapListDoesNotDownloadAllEmbeddedPictures() {
        enqueue("[]"); api.maps(Profile("user","a","user",null)); val request=server.takeRequest()
        assertEquals("id,name",request.requestUrl!!.queryParameter("select")); assertTrue(request.requestUrl!!.queryParameter("or")!!.contains("is_public.eq.true"))
    }
    @Test fun deletesOnlySelectedMapAndRequiresServerConfirmation() {
        val id = "0a2b8a1c-efa1-4efb-b56e-c43cb16e37db"
        enqueue("""[{"id":"user","role":"admin"}]""")
        enqueue("""[{"id":"$id"}]""")
        api.deleteMap(id)
        assertEquals("GET", server.takeRequest().method)
        val request = server.takeRequest()
        assertEquals("DELETE", request.method)
        assertEquals("/rest/v1/maps", request.requestUrl!!.encodedPath)
        assertEquals("eq." + id, request.requestUrl!!.queryParameter("id"))
        assertEquals("return=representation", request.getHeader("Prefer"))
    }
    @Test fun mapDeletionRequiresAdministratorAndRejectsEmptyResponse() {
        val id = "0a2b8a1c-efa1-4efb-b56e-c43cb16e37db"
        enqueue("""[{"id":"user","role":"user"}]""")
        assertThrows(IllegalArgumentException::class.java) { api.deleteMap(id) }
        assertEquals(1, server.requestCount)
        enqueue("""[{"id":"user","role":"admin"}]""")
        enqueue("[]")
        assertThrows(IllegalStateException::class.java) { api.deleteMap(id) }
        assertEquals(3, server.requestCount)
    }
    @Test fun refreshesExpiredSessionBeforeDatabaseRead() {
        store.session=store.session!!.copy(expiresAt=0)
        enqueue("""{"access_token":"renewed","refresh_token":"next","expires_in":3600,"user":{"id":"user","email":"a@example.invalid"}}"""); enqueue("[]")
        api.rows("profiles")
        assertTrue(server.takeRequest().path!!.contains("grant_type=refresh_token")); assertEquals("Bearer renewed",server.takeRequest().getHeader("Authorization"))
    }
    @Test fun invalidRefreshClearsSessionButNetworkFailuresDoNot() {
        store.session=store.session!!.copy(expiresAt=0); enqueue("{}",401)
        assertThrows(ApiFailure::class.java) { api.rows("profiles") }; assertNull(store.session)
    }
    @Test fun profileRoleComesFromServer() { enqueue("""[{"id":"user","role":"admin","organization_id":"org"}]"""); val p=api.profile(); assertTrue(p.admin); assertEquals("org",p.organizationId) }
    @Test fun noProfileDefaultsToOrdinaryUser() { enqueue("[]"); assertFalse(api.profile().admin) }
    @Test fun publicStorageImagesFollowConfiguredProxy() {
        enqueue("image"); api.image("https://old-project.supabase.co/storage/v1/object/public/reference-images/a.jpg")
        val request = server.takeRequest()
        assertEquals(server.hostName,request.requestUrl!!.host)
        assertEquals("/storage/v1/object/authenticated/reference-images/a.jpg", request.path)
        assertEquals("Bearer access", request.getHeader("Authorization"))
        assertEquals("public-test", request.getHeader("apikey"))
    }
    @Test fun privateReferenceImagesUseAuthenticatedDownload() {
        enqueue("reference"); assertArrayEquals("reference".toByteArray(), api.referenceImage("ref-id"))
        val request = server.takeRequest()
        assertEquals("/storage/v1/object/authenticated/reference-images/ref-id_reference.jpg", request.path)
        assertEquals("Bearer access", request.getHeader("Authorization"))
        assertEquals("public-test", request.getHeader("apikey"))
    }
    @Test fun privateMapImagesUseAuthenticatedDownload() {
        enqueue("map"); assertArrayEquals("map".toByteArray(), api.image("https://old-project.supabase.co/storage/v1/object/public/maps/a%20map.jpg"))
        val request = server.takeRequest()
        assertEquals("/storage/v1/object/authenticated/maps/a%20map.jpg", request.path)
        assertEquals("Bearer access", request.getHeader("Authorization"))
    }
    @Test fun genuinelyPublicMapImagesStillWork() {
        enqueue("{}", 403); enqueue("map")
        assertArrayEquals("map".toByteArray(), api.image("https://old-project.supabase.co/storage/v1/object/public/maps/a.jpg"))
        assertEquals("Bearer access", server.takeRequest().getHeader("Authorization"))
        val request = server.takeRequest()
        assertEquals("/storage/v1/object/public/maps/a.jpg", request.path)
        assertNull(request.getHeader("Authorization"))
    }
    @Test fun nonStorageImagesDoNotReceiveDatabaseCredentials() {
        enqueue("image"); api.image(server.url("/outside.jpg").toString())
        val request = server.takeRequest()
        assertNull(request.getHeader("Authorization")); assertNull(request.getHeader("apikey"))
    }
    @Test fun signedStorageImageRetainsQuery() {
        enqueue("image"); api.image("https://old-project.supabase.co/storage/v1/object/sign/maps/a.jpg?token=test-signed")
        val request = server.takeRequest()
        assertEquals("test-signed", request.requestUrl!!.queryParameter("token")); assertNull(request.getHeader("Authorization"))
    }
    @Test fun embeddedMapImageDoesNotNeedNetwork() { assertArrayEquals("map".toByteArray(),api.image("data:image/jpeg;base64,bWFw")); assertEquals(0,server.requestCount) }
    @Test fun obstacleResponseMustCorrespondToCurrentFrame() {
        enqueue("""{"policy_version":2,"profile":"indoor","distance_available":false,"automatic_detour":false,"level":"unknown","message":"请留意环境","frame_id":"old","detections":[],"inference_ms":20}""")
        assertThrows(IllegalArgumentException::class.java) { api.obstacle(byteArrayOf(1),"new") }
        val body=server.takeRequest().body.readUtf8(); assertTrue(body.contains("name=\"file\"")); assertTrue(body.contains("name=\"frame_id\""))
    }
    @Test fun rejectsObstacleServiceWithDistanceClaims() {
        val row=JsonParser.parseString("""{"policy_version":2,"profile":"indoor","distance_available":true,"automatic_detour":false,"level":"unknown","message":"安全","frame_id":"x","detections":[]}""").asJsonObject
        assertThrows(IllegalArgumentException::class.java) { NaviJson.obstacle(row) }
    }
    @Test fun queryParametersAreEncoded() { enqueue("[]"); api.rows("profiles",mapOf("email" to "eq.a+b@example.invalid")); assertEquals("eq.a+b@example.invalid",server.takeRequest().requestUrl!!.queryParameter("email")) }
    @Test fun healthChecksBothServices() { enqueue("{\"status\":\"healthy\"}"); enqueue("{}"); api.checkConnection(); assertEquals("/health",server.takeRequest().path); assertEquals("/auth/v1/settings",server.takeRequest().path) }
    @Test fun connectionRejectsEmbeddedCredentialsAndPrivateKey() {
        assertThrows(IllegalArgumentException::class.java) { Connection("https://u:p@example.com","https://example.com","public").validate() }
        assertThrows(IllegalArgumentException::class.java) { Connection("https://example.com","https://example.com","sb_secret_test").validate() }
    }
}
