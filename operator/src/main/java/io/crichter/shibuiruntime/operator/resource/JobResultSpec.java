package io.crichter.shibuiruntime.operator.resource;

/** A JobResult's spec (operator D24): `result`, optional, the text of the job's `result.json`. */
public class JobResultSpec {
    private String result;

    public String getResult() {
        return result;
    }

    public void setResult(String result) {
        this.result = result;
    }
}
