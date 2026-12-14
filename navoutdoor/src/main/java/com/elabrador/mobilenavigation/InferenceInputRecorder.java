package com.elabrador.mobilenavigation;

import com.elabrador.mobilenavigation.archive.NavigationArchive;
import org.json.JSONObject;
import java.io.ByteArrayOutputStream;
import java.util.concurrent.*;
import java.util.zip.GZIPOutputStream;

final class InferenceInputRecorder {
    private static final ThreadPoolExecutor worker=new ThreadPoolExecutor(1,1,0,TimeUnit.SECONDS,
        new ArrayBlockingQueue<>(4),r->{Thread t=new Thread(r,"inference-input-archive");t.setDaemon(true);return t;});
    static void offer(byte[] rgb,int w,int h,int stride,byte[] aligned,int dw,int dh,int ds,float units,
                      InferenceCapture capture,FrameEvidence e) {
        if(!NavigationRecording.accepts(e))return;
        try {worker.execute(()->NavigationRecording.safe(()->{
            JSONObject meta=NavigationRecording.evidence(e);
            NavigationRecording.put(meta,"capture",capture==null?null:capture.metadata);
            NavigationRecording.put(meta,"width",w);NavigationRecording.put(meta,"height",h);NavigationRecording.put(meta,"jpeg_quality",80);
            NavigationArchive.blobFor(e.recordingSessionId,"inference_rgb","jpg",ArchiveImages.jpeg(rgb,w,h,stride),meta);
            if(capture!=null)depth("inference_raw_depth",capture.raw.data,capture.raw.width,capture.raw.height,capture.raw.stride,capture.raw.units,e,capture);
            else NavigationArchive.problemFor(e.recordingSessionId,"missing_raw_depth",NavigationRecording.evidence(e));
            depth("inference_aligned_depth",aligned,dw,dh,ds,units,e,capture);
        }));}catch(RejectedExecutionException error){NavigationArchive.problemFor(e.recordingSessionId,"inference_input_queue_full",NavigationRecording.evidence(e));}
    }

    static void offerPhone(byte[] rgb, float[] depth, float fx, float fy, float cx, float cy,
                           FrameEvidence evidence) {
        if (!NavigationRecording.accepts(evidence)) return;
        try {
            worker.execute(() -> NavigationRecording.safe(() -> {
                int width = MonocularDepth.WIDTH;
                int height = MonocularDepth.HEIGHT;
                JSONObject imageMetadata = phoneRasterMetadata(evidence, fx, fy, cx, cy);
                NavigationRecording.put(imageMetadata, "format", "png");
                NavigationRecording.put(imageMetadata, "pixel_format", "rgb8");
                try {
                    NavigationArchive.blobFor(evidence.recordingSessionId, "inference_rgb", "png",
                            ArchiveImages.png(rgb, width, height), imageMetadata);
                } catch (RuntimeException error) {
                    NavigationRecording.put(imageMetadata, "error", error.toString());
                    NavigationArchive.problemFor(evidence.recordingSessionId, "inference_rgb_encode_error",
                            imageMetadata);
                }
                ByteArrayOutputStream compressed = new ByteArrayOutputStream();
                try (GZIPOutputStream gzip = new GZIPOutputStream(compressed)) {
                    gzip.write(ArchiveBinary.floats(depth));
                } catch (java.io.IOException error) {
                    JSONObject problem = NavigationRecording.evidence(evidence);
                    NavigationRecording.put(problem, "error", error.toString());
                    NavigationArchive.problemFor(evidence.recordingSessionId, "depth_write_error", problem);
                    return;
                }
                JSONObject depthMetadata = phoneRasterMetadata(evidence, fx, fy, cx, cy);
                NavigationRecording.put(depthMetadata, "format", "gzip:little_endian_float32_m_z");
                NavigationRecording.put(depthMetadata, "depth_origin", "Metric3D");
                NavigationArchive.blobFor(evidence.recordingSessionId, "phone_metric_depth", "gz",
                        compressed.toByteArray(), depthMetadata);
            }));
        } catch (RejectedExecutionException error) {
            NavigationArchive.problemFor(evidence.recordingSessionId, "inference_input_queue_full",
                    NavigationRecording.evidence(evidence));
        }
    }

    private static JSONObject phoneRasterMetadata(FrameEvidence evidence, float fx, float fy,
                                                  float cx, float cy) {
        JSONObject metadata = NavigationRecording.evidence(evidence);
        NavigationRecording.put(metadata, "width", MonocularDepth.WIDTH);
        NavigationRecording.put(metadata, "height", MonocularDepth.HEIGHT);
        NavigationRecording.put(metadata, "fx_px", fx);
        NavigationRecording.put(metadata, "fy_px", fy);
        NavigationRecording.put(metadata, "cx_px", cx);
        NavigationRecording.put(metadata, "cy_px", cy);
        return metadata;
    }
    private static void depth(String kind,byte[] bytes,int w,int h,int stride,float units,FrameEvidence e,InferenceCapture capture) {
        try {
            ByteArrayOutputStream compressed=new ByteArrayOutputStream();
            try(GZIPOutputStream gzip=new GZIPOutputStream(compressed)){gzip.write(bytes);}
            JSONObject meta=NavigationRecording.evidence(e);
            NavigationRecording.put(meta,"width",w);NavigationRecording.put(meta,"height",h);NavigationRecording.put(meta,"stride_bytes",stride);
            NavigationRecording.put(meta,"depth_unit_m",units);NavigationRecording.put(meta,"format","gzip:little_endian_uint16_Z16_with_row_stride");
            NavigationRecording.put(meta,"uncompressed_bytes",bytes.length);NavigationRecording.put(meta,"capture",capture==null?null:capture.metadata);
            NavigationArchive.blobFor(e.recordingSessionId,kind,"gz",compressed.toByteArray(),meta);
        }catch(Exception error){NavigationArchive.problemFor(e.recordingSessionId,"depth_write_error",NavigationRecording.j("error",error.toString()));}
    }
    static void finish(){
        try {worker.prestartCoreThread();FutureTask<Void> barrier=new FutureTask<>(()->null);if(!worker.getQueue().offer(barrier,5,TimeUnit.SECONDS))throw new TimeoutException("Input queue did not drain");barrier.get(10,TimeUnit.SECONDS);}
        catch(Exception error){NavigationArchive.problemFor(NavigationArchive.activeSessionId(),"inference_input_flush_error",NavigationRecording.j("error",error.toString()));}
    }
}
