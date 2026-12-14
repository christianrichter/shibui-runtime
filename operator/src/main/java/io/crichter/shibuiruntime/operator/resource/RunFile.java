package io.crichter.shibuiruntime.operator.resource;

/** A file of a run or a reply (operator R23, R24): a reference to an object in the bucket, passed on unchecked. */
public class RunFile {
    private String name;
    private String key;
    private String sha256;
    private Long bytes;

    public String getName() {
        return name;
    }

    public void setName(String name) {
        this.name = name;
    }

    public String getKey() {
        return key;
    }

    public void setKey(String key) {
        this.key = key;
    }

    public String getSha256() {
        return sha256;
    }

    public void setSha256(String sha256) {
        this.sha256 = sha256;
    }

    public Long getBytes() {
        return bytes;
    }

    public void setBytes(Long bytes) {
        this.bytes = bytes;
    }
}
