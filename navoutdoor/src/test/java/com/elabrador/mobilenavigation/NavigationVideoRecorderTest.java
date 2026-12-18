package com.elabrador.mobilenavigation;

import static org.junit.Assert.assertArrayEquals;
import static org.junit.Assert.assertEquals;

import java.nio.ByteBuffer;
import org.junit.Test;

public class NavigationVideoRecorderTest {
    @Test
    public void copiesVisibleRowsWithoutReadingFinalRowPadding() {
        ByteBuffer camera = ByteBuffer.wrap(new byte[]{0, 1, 2, 3, 0, 0, 4, 5, 6});
        camera.position(1);
        byte[] samples = new byte[8];
        NavigationVideoRecorder.transferPlane(camera, 5, 1, samples, 1, 3, 2, false);

        ByteBuffer encoder = ByteBuffer.allocate(8);
        NavigationVideoRecorder.transferPlane(encoder, 5, 1, samples, 1, 3, 2, true);

        assertArrayEquals(new byte[]{0, 1, 2, 3, 4, 5, 6, 0}, samples);
        assertArrayEquals(new byte[]{1, 2, 3, 0, 0, 4, 5, 6}, encoder.array());
        assertEquals(1, camera.position());
    }

    @Test
    public void copiesOverlappingChromaWithoutOverwritingTheOtherChannel() {
        byte[] cameraChroma = {1, 11, 2, 12, 0, 0, 3, 13, 4, 14};
        ByteBuffer cameraU = ByteBuffer.wrap(cameraChroma);
        ByteBuffer cameraV = ByteBuffer.wrap(cameraChroma);
        cameraV.position(1);
        byte[] samples = new byte[8];
        NavigationVideoRecorder.transferPlane(cameraU, 6, 2, samples, 0, 2, 2, false);
        NavigationVideoRecorder.transferPlane(cameraV, 6, 2, samples, 4, 2, 2, false);
        assertArrayEquals(new byte[]{1, 2, 3, 4, 11, 12, 13, 14}, samples);

        // The destination codec can use a different U/V order in the same backing buffer.
        byte[] encoderChroma = new byte[10];
        ByteBuffer encoderV = ByteBuffer.wrap(encoderChroma);
        ByteBuffer encoderU = ByteBuffer.wrap(encoderChroma);
        encoderU.position(1);
        NavigationVideoRecorder.transferPlane(encoderU, 6, 2, samples, 0, 2, 2, true);
        NavigationVideoRecorder.transferPlane(encoderV, 6, 2, samples, 4, 2, 2, true);
        assertArrayEquals(new byte[]{11, 1, 12, 2, 0, 0, 13, 3, 14, 4}, encoderChroma);
    }
}
