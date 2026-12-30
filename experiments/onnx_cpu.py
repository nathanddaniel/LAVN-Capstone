"""CPU session settings shared by the trusted experimental ONNX adapters."""


def cpu_session(artifact, *, log_severity=None):
    import onnxruntime as ort

    provider = "CPUExecutionProvider"
    if provider not in ort.get_available_providers():
        raise ValueError("ONNX Runtime CPU execution provider is unavailable")
    options = ort.SessionOptions()
    options.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
    options.intra_op_num_threads = 2
    options.inter_op_num_threads = 1
    options.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
    options.add_session_config_entry("session.intra_op.allow_spinning", "0")
    options.add_session_config_entry("session.inter_op.allow_spinning", "0")
    if log_severity is not None:
        options.log_severity_level = log_severity
    session = ort.InferenceSession(artifact, sess_options=options, providers=[provider], enable_fallback=False)
    if session.get_providers() != [provider]:
        raise ValueError("expected only the ONNX Runtime CPU execution provider")
    return session


def tensor_contract(nodes):
    return tuple((node.name, tuple(node.shape), node.type) for node in nodes)
