package com.seaway.guideassistant.naviindoor.data
import org.junit.Assert.*
import org.junit.Test
import java.io.IOException
import java.util.concurrent.CancellationException
class TransferRetryTest {
    @Test fun transientCertificateFailureCanRecoverWithoutUserRetapping(){
        var calls=0;val attempts=mutableListOf<Int>()
        val result=TransferRetry({}).run(retrying={attempts.add(it)}) { calls++;if(calls<3)throw ApiFailure(526,"upstream");"ok" }
        assertEquals("ok",result);assertEquals(3,calls);assertEquals(listOf(2,3),attempts)
    }
    @Test fun permissionsErrorsAreNotRetried(){
        var calls=0
        assertThrows(ApiFailure::class.java){TransferRetry({}).run{calls++;throw ApiFailure(403,"denied")}}
        assertEquals(1,calls)
    }
    @Test fun leavingThePageStopsRetries(){
        var cancelled=false;var calls=0
        assertThrows(CancellationException::class.java){TransferRetry({}).run(active={if(cancelled)throw CancellationException()}){
            calls++;cancelled=true;throw IOException("cancelled")
        }}
        assertEquals(1,calls)
    }
}
