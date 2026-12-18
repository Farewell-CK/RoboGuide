package com.seaway.guideassistant.naviindoor.data
import com.google.gson.*
import com.seaway.guideassistant.naviindoor.core.*
import okhttp3.mockwebserver.*
import org.junit.*
import org.junit.Assert.*
import org.junit.rules.TemporaryFolder
import java.io.File
import java.time.Instant
import java.util.concurrent.CancellationException
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.atomic.AtomicInteger

class RoutePublisherTest {
    @get:Rule val temp=TemporaryFolder()
    private lateinit var server:MockWebServer
    private lateinit var api:NaviApi
    private val user=Profile("u","e","admin",null)
    private fun vector()=List(768){if(it==0)1.0 else 0.0}
    private var header:JsonObject?=null
    private val rows=ConcurrentHashMap<String,JsonObject>()
    private val photoCalls=ConcurrentHashMap<String,AtomicInteger>()
    private val encodes=AtomicInteger()
    private var failPhoto:String?=null
    private var badReadback=false
    private var failSecondFeature=false
    @Before fun setup(){
        server=MockWebServer()
        server.dispatcher=object:Dispatcher(){override fun dispatch(request:RecordedRequest):MockResponse{
            val path=request.requestUrl!!.encodedPath
            fun response(value:Any)=MockResponse().setBody(NaviJson.gson.toJson(value))
            if(path=="/encode/preprocessed"){
                val count=encodes.incrementAndGet()
                if(failSecondFeature && count==2)return MockResponse().setResponseCode(400).setBody("{\"detail\":\"frame rejected\"}")
                return response(mapOf("embedding" to vector(),"profile" to "static-local-v2","person_processing" to true,"person_ratio" to .1,
                    "mask_base64" to "AQID","geometry_mask_profile" to "person-exclusion-v1"))
            }
            if(path.startsWith("/storage/v1/object/reference-images/")){
                val id=path.substringAfterLast('/').removeSuffix("_reference.jpg")
                photoCalls.computeIfAbsent(id){AtomicInteger()}.incrementAndGet()
                if(id==failPhoto)return MockResponse().setResponseCode(503).setBody("{\"message\":\"temporary\"}")
                return response(mapOf("Key" to id))
            }
            if(path=="/rest/v1/navigation_paths"){
                if(request.method=="POST"){header=JsonParser.parseString(request.body.readUtf8()).asJsonObject;return response(emptyMap<String,String>())}
                assertEquals("eq.u",request.requestUrl!!.queryParameter("user_id"))
                return response(listOfNotNull(header))
            }
            if(path=="/rest/v1/path_waypoints"){
                if(request.method=="POST"){
                    JsonParser.parseString(request.body.readUtf8()).asJsonArray.forEach{val row=it.asJsonObject;rows[row.get("id").asString]=row}
                    return response(emptyMap<String,String>())
                }
                val sorted=rows.values.sortedBy{it.get("sequence_number").asInt}
                if(request.requestUrl!!.queryParameter("select")=="sequence_number")return response(sorted.map{mapOf("sequence_number" to it.get("sequence_number").asInt)})
                val output=sorted.map{it.deepCopy()}
                if(badReadback && output.isNotEmpty())output.first().add("embedding",NaviJson.gson.toJsonTree(List(768){0.0}))
                return response(output)
            }
            if(path=="/rest/v1/place_embeddings")return response(emptyMap<String,String>())
            return MockResponse().setResponseCode(404).setBody("{}")
        }}
        server.start()
        val store=object:SessionStore{override var session:AuthSession?=AuthSession("access","refresh",Instant.now().epochSecond+3600,"u","e")}
        api=NaviApi(Connection(server.url("/").toString(),server.url("/").toString(),"test-public"),store)
    }
    @After fun close(){api.close();server.shutdown()}
    private fun draft(corner:Boolean=false):RouteDraft{
        val d=RouteDraft.create(temp.newFolder(),"办公室到电梯","a","b",user,api.connection.database,"static-local-v2")
        d.append(byteArrayOf(1),0.0)
        if(corner){
            File(d.directory,"before.jpg").writeBytes(byteArrayOf(5));File(d.directory,"middle.jpg").writeBytes(byteArrayOf(6))
            d.append(byteArrayOf(2),90.0,Turn.right,views=listOf(RawView("before","before.jpg",0.0),RawView("middle","middle.jpg",45.0)))
        }else d.append(byteArrayOf(2),0.0)
        d.append(byteArrayOf(3),if(corner)90.0 else 0.0)
        return d
    }
    private fun publisher(active:()->Unit={})=RoutePublisher(api,user,IndoorReferenceStore(temp.root,api.connection.database,user.id),mapOf("a" to "办公室","b" to "电梯"),active=active,retries=TransferRetry({}))
    @Test fun successfulPublicationIncludesSideViewsAndEndsAfterServerReadback(){
        val d=draft(true);val stages=mutableListOf<PublishProgress>()
        val saved=publisher().publish(d){stages.add(it);if(it.stage!=PublishStage.complete)assertFalse(File(d.directory,"uploaded").exists())}
        assertEquals(5,d.featureCount);assertEquals(5,encodes.get());assertEquals(5,photoCalls.size)
        assertEquals(PublishStage.complete,stages.last().stage)
        assertTrue(stages.indexOfFirst{it.stage==PublishStage.photos}>stages.indexOfLast{it.stage==PublishStage.features})
        assertTrue(stages.any{it.stage==PublishStage.verifying});assertTrue(File(d.directory,"uploaded").isFile)
        assertEquals(2,saved.waypoints[1].views!!.size)
    }
    @Test fun uploadedPhotosAndExtractedFeaturesAreReusedAfterPhotoFailure(){
        val d=draft();val first=d.manifest.samples.first().id;failPhoto=d.manifest.samples.last().id
        assertThrows(ApiFailure::class.java){publisher().publish(d){}}
        assertEquals(3,RouteDraft.load(d.directory).featureCount);assertEquals(1,photoCalls[first]!!.get())
        assertFalse(File(d.directory,"uploaded").exists());assertNull(header)
        failPhoto=null
        publisher().publish(RouteDraft.load(d.directory)){}
        assertEquals(3,encodes.get());assertEquals(1,photoCalls[first]!!.get());assertTrue(File(d.directory,"uploaded").exists())
    }
    @Test fun cancellationKeepsAcknowledgedPhotosAndDoesNotPublishAPartialRoute(){
        val d=draft();var cancelled=false
        assertThrows(CancellationException::class.java){publisher{if(cancelled)throw CancellationException()}.publish(d){if(it.stage==PublishStage.photos && it.done==1)cancelled=true}}
        assertEquals(PublishStage.paused,RoutePublisher.state(d).progress.stage);assertNull(header)
        cancelled=false;publisher().publish(RouteDraft.load(d.directory)){}
        assertEquals(3,encodes.get());assertEquals(1,photoCalls[d.manifest.samples.first().id]!!.get())
    }
    @Test fun extractionFailurePersistsCompletedFramesAndResumesAtTheMissingFrame(){
        val d=draft();failSecondFeature=true
        assertThrows(ApiFailure::class.java){publisher().publish(d){}}
        assertEquals(1,RouteDraft.load(d.directory).featureCount)
        failSecondFeature=false;val events=mutableListOf<PublishProgress>()
        publisher().publish(RouteDraft.load(d.directory)){events.add(it)}
        assertEquals(4,encodes.get());assertEquals(1,events.first{it.stage==PublishStage.features}.done)
    }
    @Test fun invalidServerReadbackCannotBeReportedAsACompletedRoute(){
        val d=draft();badReadback=true
        assertThrows(IllegalArgumentException::class.java){publisher().publish(d){}}
        assertFalse(File(d.directory,"uploaded").exists());assertEquals(PublishStage.failed,RoutePublisher.state(d).progress.stage)
        badReadback=false;publisher().publish(RouteDraft.load(d.directory)){}
        assertEquals(3,encodes.get());assertTrue(photoCalls.values.all{it.get()==1})
    }
}
