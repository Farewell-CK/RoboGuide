package com.seaway.guideassistant.naviindoor.runtime
import com.seaway.guideassistant.naviindoor.core.*
import com.seaway.guideassistant.naviindoor.data.*
import okhttp3.mockwebserver.*
import org.junit.*
import org.junit.Assert.*
import org.junit.rules.TemporaryFolder
import java.time.Instant
import java.util.concurrent.CancellationException
class IndoorFrameVerifierTest {
    @get:Rule val temp=TemporaryFolder()
    private lateinit var server:MockWebServer
    private lateinit var api:NaviApi
    private lateinit var verifier:IndoorFrameVerifier
    private val user=Profile("u","e","admin",null)
    private val fake=FakeGeometry()
    private var missing=false
    private fun v()=List(768){if(it==0)1.0 else 0.0}
    private val refs=listOf(LocationReference("r","n","办公室",v()))
    private fun scene()=SceneEncoding(v(),"raw-v1",mask=byteArrayOf(3))
    private class FakeGeometry:GeometryMatcher {
        val prepared=mutableSetOf<String>();var comparisons=0
        override fun isPrepared(id:String)=id in prepared
        override fun prepare(references:List<LocalGeometryVerifier.Reference>){prepared.addAll(references.map{it.id})}
        override fun verify(image:ByteArray,mask:ByteArray?,references:List<LocalGeometryVerifier.Reference>):Map<String,GeometryEvidence>{
            comparisons++;return references.associate{it.id to GeometryEvidence(GeometryState.verified,40,30,.4,6,it.id)}
        }
        override fun close(){prepared.clear()}
    }
    @Before fun setup(){
        server=MockWebServer();server.dispatcher=object:Dispatcher(){override fun dispatch(request:RecordedRequest):MockResponse{
            if(request.requestUrl!!.encodedPath.startsWith("/storage/v1/object/authenticated/"))
                return if(missing)MockResponse().setResponseCode(404).setBody("{}") else MockResponse().setBody("photo")
            if(request.requestUrl!!.encodedPath=="/encode/preprocessed")return MockResponse().setBody(NaviJson.gson.toJson(mapOf(
                "embedding" to v(),"profile" to "raw-v1","person_processing" to true,"person_ratio" to .1,"mask_base64" to "AQID","geometry_mask_profile" to "person-exclusion-v1")))
            return MockResponse().setResponseCode(404).setBody("{}")
        }};server.start()
        val store=object:SessionStore{override var session:AuthSession?=AuthSession("a","r",Instant.now().epochSecond+3600,"u","e")}
        api=NaviApi(Connection(server.url("/").toString(),server.url("/").toString(),"public-test"),store)
        verifier=IndoorFrameVerifier(temp.root,fake)
    }
    @After fun close(){verifier.close();api.close();server.shutdown()}
    @Test fun coldPreparationIsSeparateFromTheNextFreshComparison(){
        val first=verifier.locations(api,user,refs,byteArrayOf(9),scene())
        assertTrue(first.preparationPerformed);assertTrue(first.local.isEmpty());assertEquals(0,fake.comparisons)
        assertEquals(2,server.requestCount)
        val second=verifier.locations(api,user,refs,byteArrayOf(8),scene())
        assertFalse(second.preparationPerformed);assertTrue(second.local.getValue("r").reliable)
        assertEquals(1,fake.comparisons);assertEquals(2,server.requestCount)
    }
    @Test fun existingPhotosAndMasksArePreparedWithoutRedownloading(){
        val store=IndoorReferenceStore(temp.root,api.connection.database,user.id)
        store.save("r",byteArrayOf(1));store.save("r",byteArrayOf(2),true)
        assertTrue(verifier.locations(api,user,refs,byteArrayOf(9),scene()).preparationPerformed)
        assertFalse(verifier.locations(api,user,refs,byteArrayOf(8),scene()).preparationPerformed)
        assertEquals(0,server.requestCount);assertEquals(1,fake.comparisons)
    }
    @Test fun actuallyMissingOldPhotosDoNotTriggerEndlessPreparation(){
        missing=true
        assertTrue(verifier.locations(api,user,refs,byteArrayOf(9),scene()).preparationPerformed)
        val count=server.requestCount
        val next=verifier.locations(api,user,refs,byteArrayOf(8),scene())
        assertFalse(next.preparationPerformed);assertEquals(GeometryState.missing,next.local.getValue("r").state)
        assertEquals(count,server.requestCount);assertEquals(0,fake.comparisons)
    }
    @Test fun routeComparisonsKeepTheirExistingFreshnessPolicy(){
        val path=IndoorPath("route","route","a","b",listOf(Waypoint("r",0,v(),0.0),Waypoint("end",1,v(),0.0)))
        val result=verifier.route(api,user,path,listOf(0),byteArrayOf(9),scene(),0.0)
        assertFalse(result.preparationPerformed);assertTrue(result.local.getValue(0).reliable)
        assertEquals(1,fake.comparisons)
    }
    @Test fun cancellingPreparationStopsBeforeFetchingTheNextReference(){
        val two=refs+LocationReference("other","other-node","电梯",v());var cancelled=false
        assertThrows(CancellationException::class.java){verifier.locations(api,user,two,byteArrayOf(9),scene(),
            active={if(cancelled)throw CancellationException()}){done,_->if(done==1)cancelled=true}}
        assertEquals(2,server.requestCount);assertEquals(0,fake.comparisons)
        cancelled=false
        assertTrue(verifier.locations(api,user,two,byteArrayOf(8),scene()).preparationPerformed)
        assertEquals(4,server.requestCount)
    }
}
