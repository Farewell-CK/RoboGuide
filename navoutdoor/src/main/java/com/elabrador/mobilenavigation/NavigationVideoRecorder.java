package com.elabrador.mobilenavigation;

import android.media.*;
import android.os.SystemClock;
import com.elabrador.mobilenavigation.archive.NavigationArchive;
import org.json.JSONArray;
import org.json.JSONObject;
import java.io.File;
import java.nio.ByteBuffer;
import java.util.concurrent.*;

/** Encodes camera frames to independently playable hardware AVC segments. */
final class NavigationVideoRecorder {
    private static final ExecutorService worker=Executors.newSingleThreadExecutor(r->{Thread t=new Thread(r,"navigation-video");t.setDaemon(true);t.setPriority(Thread.MIN_PRIORITY);return t;});
    // At 1080x1080 YUV this bounds the phone frame buffers to about 13.4 MiB.
    private static final Semaphore capacity=new Semaphore(8);
    private static final ConcurrentLinkedQueue<byte[]> phoneBuffers = new ConcurrentLinkedQueue<>();
    private static NavigationRecording.CameraSegment offeredSegment;
    private static final VideoFrameCadence cadence=new VideoFrameCadence();
    private static Encoder encoder;
    static synchronized void offer(NavigationRecording.CameraSegment segment, byte[] rgb, int w, int h,
                                   int stride, double unixMs, long frameNumber) {
        if (!NavigationRecording.active(segment)) return;
        long capture=SystemClock.elapsedRealtimeNanos()-(long)Math.max(0,System.currentTimeMillis()-unixMs)*1000000L;
        if (!admit(segment, capture)) return;
        // The caller owns a fresh RGB byte array for every RealSense frame.
        enqueue(segment, rgb, w, h, stride, capture, frameNumber, unixMs, false, 0);
    }

    static synchronized void offerPhone(NavigationRecording.CameraSegment segment, Image image,
                                        int rotationDegrees, long frameNumber) {
        long capture = image.getTimestamp();
        if (!NavigationRecording.active(segment) || !admit(segment, capture)) return;
        double unixMs = System.currentTimeMillis() - (SystemClock.elapsedRealtimeNanos() - capture) / 1_000_000.0;
        int width = image.getWidth();
        int height = image.getHeight();
        int size = width * height * 3 / 2;
        byte[] yuv = phoneBuffers.poll();
        if (yuv == null || yuv.length != size) yuv = new byte[size];
        try {
            // ImageReader closes the image as soon as its callback returns.
            transferYuv420(image, yuv, width, height, false);
        } catch (RuntimeException error) {
            phoneBuffers.add(yuv);
            capacity.release();
            NavigationArchive.problemFor(segment.sessionId, "video_frame_dropped", segment.tag(
                    NavigationRecording.j("reason", "camera_video_copy_failed", "capture_ns", capture,
                            "error", error.toString())));
            return;
        }
        enqueue(segment, yuv, width, height, 0, capture, frameNumber, unixMs, true, rotationDegrees);
    }

    private static boolean admit(NavigationRecording.CameraSegment segment, long capture) {
        if (offeredSegment != segment) {
            offeredSegment = segment;
            cadence.reset();
        }
        if (!cadence.accept(capture)) return false;
        if (capacity.tryAcquire()) return true;
        NavigationArchive.problemFor(segment.sessionId, "video_frame_dropped",
                segment.tag(NavigationRecording.j("reason", "encoder_queue_full", "capture_ns", capture)));
        return false;
    }

    private static void enqueue(NavigationRecording.CameraSegment segment, byte[] pixels,
                                int width, int height, int rgbStride, long capture, long frameNumber,
                                double unixMs, boolean phoneYuv, int rotationDegrees) {
        worker.execute(()->{
            try {
                if (encoder != null && (encoder.segment != segment || encoder.width != width ||
                        encoder.height != height || encoder.rotationDegrees != rotationDegrees ||
                        capture < encoder.start || capture - encoder.start >= 30_000_000_000L)) closeEncoder();
                if (encoder == null) encoder = new Encoder(segment, width, height, capture, rotationDegrees);
                encoder.frame(pixels, rgbStride, capture, frameNumber, unixMs, phoneYuv);
            }catch(Exception error){NavigationArchive.problemFor(segment.sessionId,"video_encoding_error",
                    segment.tag(NavigationRecording.j("error",error.toString(),"capture_ns",capture,
                            "width",width,"height",height)));
                if(encoder!=null){encoder.abort();encoder=null;}
            } finally {
                if (phoneYuv) phoneBuffers.add(pixels);
                capacity.release();
            }
        });
    }

    private static void transferYuv420(Image image, byte[] packed, int width, int height,
                                       boolean writeToImage) {
        Image.Plane[] planes = image.getPlanes();
        int offset = 0;
        for (int plane = 0; plane < 3; plane++) {
            int planeWidth = plane == 0 ? width : width / 2;
            int planeHeight = plane == 0 ? height : height / 2;
            Image.Plane component = planes[plane];
            transferPlane(component.getBuffer(), component.getRowStride(), component.getPixelStride(),
                    packed, offset, planeWidth, planeHeight, writeToImage);
            offset += planeWidth * planeHeight;
        }
    }

    /** The image buffer may omit padding after the last row, and U/V may overlap. */
    static void transferPlane(ByteBuffer buffer, int rowStride, int pixelStride, byte[] packed,
                              int offset, int width, int height, boolean writeToImage) {
        ByteBuffer plane = buffer.duplicate();
        int planeStart = plane.position();
        byte[] interleavedRow = pixelStride > 1 && !writeToImage
                ? new byte[(width - 1) * pixelStride + 1] : null;
        for (int row = 0; row < height; row++) {
            int planeRow = planeStart + row * rowStride;
            int packedRow = offset + row * width;
            if (pixelStride == 1) {
                plane.position(planeRow);
                if (writeToImage) plane.put(packed, packedRow, width);
                else plane.get(packed, packedRow, width);
            } else if (writeToImage) {
                for (int x = 0; x < width; x++) {
                    plane.put(planeRow + x * pixelStride, packed[packedRow + x]);
                }
            } else if (interleavedRow != null) {
                plane.position(planeRow);
                plane.get(interleavedRow);
                for (int x = 0; x < width; x++) {
                    packed[packedRow + x] = interleavedRow[x * pixelStride];
                }
            }
        }
    }

    static synchronized void endSegment(NavigationRecording.CameraSegment segment) {
        worker.execute(() -> {
            if (encoder != null && encoder.segment == segment) closeEncoder();
        });
    }

    private static void closeEncoder() {
        if (encoder == null) return;
        try {
            encoder.close();
        } catch (Exception error) {
            NavigationArchive.problemFor(encoder.id, "video_seal_error",
                    encoder.segment.tag(NavigationRecording.j("error", error.toString())));
            encoder.abort();
        } finally {
            encoder = null;
        }
    }

    static void finish() {
        Future<?> barrier = worker.submit(NavigationVideoRecorder::closeEncoder);
        try {barrier.get(10,TimeUnit.SECONDS);}
        catch(Exception error){NavigationArchive.problemFor(NavigationArchive.activeSessionId(),"video_flush_timeout",NavigationRecording.j("error",error.toString()));}
    }
    private static final class Encoder {
        final NavigationRecording.CameraSegment segment;
        final String id;final int width,height;final long start;final File file;
        final int rotationDegrees;
        final int targetBitrate;
        MediaCodec codec;MediaMuxer muxer;int track=-1;boolean started;int frameCount;long lastPts=-1;JSONArray frames=new JSONArray();
        final byte[][] rowBuffers=new byte[3][];
        Encoder(NavigationRecording.CameraSegment segment, int width, int height, long start,
                int rotationDegrees) throws Exception {
            this.segment = segment;
            this.id=segment.sessionId;this.width=width;this.height=height;this.start=start;
            this.rotationDegrees = rotationDegrees;
            file=NavigationArchive.stagingFileFor(id,"mp4");
            try {
                MediaCodecInfo selected=null;
                for(MediaCodecInfo info:new MediaCodecList(MediaCodecList.REGULAR_CODECS).getCodecInfos()) {
                    if(!info.isEncoder()||!info.isHardwareAccelerated())continue;
                    for(String type:info.getSupportedTypes())if(type.equalsIgnoreCase("video/avc")) {
                        MediaCodecInfo.CodecCapabilities caps=info.getCapabilitiesForType(type);
                        for(int color:caps.colorFormats)if(color==MediaCodecInfo.CodecCapabilities.COLOR_FormatYUV420Flexible&&caps.getVideoCapabilities().isSizeSupported(width,height))selected=info;
                    }
                    if(selected!=null)break;
                }
                if(selected==null)throw new IllegalStateException("No hardware AVC flexible YUV encoder");
                // Preserve approximately the same bitrate per pixel when recording the full phone frame.
                int requestedBitrate = NavigationRecording.PHONE.equals(segment.source)
                        ? (int) (1_000_000L * width * height / (640L * 480L)) : 1_000_000;
                targetBitrate = selected.getCapabilitiesForType("video/avc").getVideoCapabilities()
                        .getBitrateRange().clamp(requestedBitrate);
                MediaFormat format=MediaFormat.createVideoFormat("video/avc",width,height);
                format.setInteger(MediaFormat.KEY_COLOR_FORMAT,MediaCodecInfo.CodecCapabilities.COLOR_FormatYUV420Flexible);
                format.setInteger(MediaFormat.KEY_BIT_RATE,targetBitrate);format.setInteger(MediaFormat.KEY_FRAME_RATE,15);format.setInteger(MediaFormat.KEY_I_FRAME_INTERVAL,2);
                codec=MediaCodec.createByCodecName(selected.getName());codec.configure(format,null,null,MediaCodec.CONFIGURE_FLAG_ENCODE);codec.start();
                muxer=new MediaMuxer(file.getAbsolutePath(),MediaMuxer.OutputFormat.MUXER_OUTPUT_MPEG_4);
                muxer.setOrientationHint(rotationDegrees);
                NavigationArchive.eventFor(id,"video_segment_started",segment.tag(NavigationRecording.j(
                        "capture_start_ns",start,"codec",selected.getName(),"width",width,"height",height,
                        "rotation_degrees",rotationDegrees,"fps",15,"target_bitrate",targetBitrate)));
            }catch(Exception error){abort();throw error;}
        }
        void frame(byte[] pixels, int rgbStride, long capture, long number, double unixMs,
                   boolean phoneYuv) throws Exception {
            drain(false);
            int index=codec.dequeueInputBuffer(10000);
            if(index<0){NavigationArchive.problemFor(id,"video_frame_dropped",segment.tag(NavigationRecording.j("reason","codec_input_busy","frame",number)));return;}
            android.media.Image image=codec.getInputImage(index);
            if(image==null)throw new IllegalStateException("Encoder did not expose flexible YUV image input");
            try {
                if (phoneYuv) transferYuv420(image, pixels, width, height, true);
                else fill(image, pixels, rgbStride, width, height, rowBuffers);
            } finally {
                image.close();
            }
            long pts=Math.max(lastPts+1,(capture-start)/1000);lastPts=pts;
            codec.queueInputBuffer(index,0,width*height*3/2,pts,0);
            frames.put(NavigationRecording.j("frame_number",number,"capture_elapsed_ns",capture,"capture_unix_ms",unixMs,"pts_us",pts));frameCount++;
            drain(false);
        }
        void drain(boolean eos)throws Exception {
            MediaCodec.BufferInfo info=new MediaCodec.BufferInfo();long deadline=SystemClock.elapsedRealtime()+3000;
            while(true) {
                int index=codec.dequeueOutputBuffer(info,eos?10000:0);
                if(index==MediaCodec.INFO_OUTPUT_FORMAT_CHANGED){if(started)throw new IllegalStateException("Repeated encoder format");track=muxer.addTrack(codec.getOutputFormat());muxer.start();started=true;continue;}
                if(index<0){if(!eos)return;if(SystemClock.elapsedRealtime()>deadline)throw new IllegalStateException("Encoder EOS timed out");continue;}
                try {
                    ByteBuffer data=codec.getOutputBuffer(index);
                    if((info.flags&MediaCodec.BUFFER_FLAG_CODEC_CONFIG)!=0)info.size=0;
                    if(info.size>0){if(!started||data==null)throw new IllegalStateException("Missing video format");data.position(info.offset);data.limit(info.offset+info.size);muxer.writeSampleData(track,data,info);}
                }finally{codec.releaseOutputBuffer(index,false);}
                if((info.flags&MediaCodec.BUFFER_FLAG_END_OF_STREAM)!=0)return;
            }
        }
        void close()throws Exception {
            if(frameCount==0){abort();return;}
            int input=codec.dequeueInputBuffer(100000);
            if(input<0)throw new IllegalStateException("Cannot finish encoder input");
            codec.queueInputBuffer(input,0,0,lastPts+1,MediaCodec.BUFFER_FLAG_END_OF_STREAM);drain(true);
            codec.stop();codec.release();codec=null;
            if(started)muxer.stop();muxer.release();muxer=null;
            JSONObject metadata=segment.tag(NavigationRecording.j("start_elapsed_ns",start,"last_pts_us",lastPts,"frame_count",frameCount,
                "width",width,"height",height,"rotation_degrees",rotationDegrees,"target_fps",15,
                "target_bitrate",targetBitrate,"codec","H.264","audio",false,"frames",frames));
            if(!NavigationArchive.fileFor(id,"navigation_video","mp4",file,metadata))throw new IllegalStateException("Could not register sealed video");
        }
        void abort(){try{if(codec!=null){codec.stop();codec.release();}}catch(Exception ignored){}finally{codec=null;}try{if(muxer!=null)muxer.release();}catch(Exception ignored){}finally{muxer=null;}}
    }
    /** Writes YUV420 using per-plane row/pixel stride (never assumes NV12 or I420 layout). */
    static void fill(android.media.Image image,byte[] rgb,int stride,int w,int h,byte[][] rows) {
        android.media.Image.Plane[] planes=image.getPlanes();
        ByteBuffer[] buffers=new ByteBuffer[3];int[] rowStrides=new int[3],pixelStrides=new int[3],lengths=new int[3];
        for(int i=0;i<3;i++){
            buffers[i]=planes[i].getBuffer();rowStrides[i]=planes[i].getRowStride();pixelStrides[i]=planes[i].getPixelStride();
            lengths[i]=((i==0?w:w/2)-1)*pixelStrides[i]+1;
            if(rows[i]==null||rows[i].length!=lengths[i])rows[i]=new byte[lengths[i]];
        }
        for(int y=0;y<h;y++){
            for(int x=0;x<w;x++) {
                int p=y*stride+x*3,r=rgb[p]&255,g=rgb[p+1]&255,b=rgb[p+2]&255;
                int l=((66*r+129*g+25*b+128)>>8)+16;
                rows[0][x*pixelStrides[0]]=(byte)Math.max(0,Math.min(255,l));
            }
            buffers[0].position(y*rowStrides[0]);buffers[0].put(rows[0]);
        }
        for(int y=0;y<h;y+=2){
            for(int x=0;x<w;x+=2) {
                int r=0,g=0,b=0;
                for(int dy=0;dy<2;dy++)for(int dx=0;dx<2;dx++){int p=(y+dy)*stride+(x+dx)*3;r+=rgb[p]&255;g+=rgb[p+1]&255;b+=rgb[p+2]&255;}
                r/=4;g/=4;b/=4;
                int u=((-38*r-74*g+112*b+128)>>8)+128,v=((112*r-94*g-18*b+128)>>8)+128;
                rows[1][x/2*pixelStrides[1]]=(byte)Math.max(0,Math.min(255,u));
                rows[2][x/2*pixelStrides[2]]=(byte)Math.max(0,Math.min(255,v));
            }
            for(int i=1;i<3;i++){
                int offset=y/2*rowStrides[i];
                if(pixelStrides[i]==1){buffers[i].position(offset);buffers[i].put(rows[i]);}
                // U/V views can share interleaved storage. Never overwrite the
                // other plane's bytes in the gaps between our chroma samples.
                else for(int x=0;x<w/2;x++)buffers[i].put(offset+x*pixelStrides[i],rows[i][x*pixelStrides[i]]);
            }
        }
    }
}
