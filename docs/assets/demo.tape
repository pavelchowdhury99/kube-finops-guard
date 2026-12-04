# docs/assets/demo.tape
# Run with: vhs docs/assets/demo.tape

Output docs/assets/demo.gif

Set Shell "bash"
Set FontSize 13
Set Width 1320
Set Height 980
Set Theme "Catppuccin Mocha"
Set Padding 16
Set Framerate 15
Set PlaybackSpeed 2.5

# Silently bootstrap helper script, clean PS1 prompt, and 4-pane tmux layout
Hide
Type "export PS1='finops-demo$ '" Enter
Type "cat << 'EOF' > /tmp/inject_spike.py" Enter
Type "from datetime import datetime, timezone" Enter
Type "from src.attribution.engine import AttributionEngine" Enter
Type "AttributionEngine().ingest_metrics([{'ts': datetime.now(timezone.utc), 'tenant_id': 'team-ml-search', 'pipeline_name': 'rag-agent-reranker', 'workload_type': 'llm-gateway', 'cpu_core_hrs': 12.0, 'mem_gb_hrs': 32.0, 'llm_model': 'gpt-4o', 'prompt_tokens': 45_000_000, 'completion_tokens': 12_000_000, 'iceberg_file_count': 0, 'iceberg_avg_file_mb': 0.0, 'rows_processed': 500_000}])" Enter
Type "EOF" Enter

# Start tmux with explicit 160x52 dimensions so all 4 panes have proper space immediately
# Pane 0 (Top): Live TenantBudgetPolicy CRD status (persistent loop, never clips)
Type `tmux new-session -d -x 160 -y 52 -s finops-demo 'while true; do out=$(kubectl --kubeconfig ./.kubeconfig get tbp 2>&1); clear; printf "%s\n" "$out"; sleep 1; done'` Enter

# Pane 1 (Second): Live Pod scaling (3 -> 1 -> 0 -> 3)
Type `tmux split-window -v -t finops-demo 'while true; do out=$(kubectl --kubeconfig ./.kubeconfig get pods -l tenant_id=team-ml-search 2>&1); clear; printf "%s\n" "$out"; sleep 1; done'` Enter

# Pane 2 (Third): Live RAG service logs (auto-reconnects when scaled to 0 and back up)
Type `tmux split-window -v -t finops-demo 'while true; do kubectl --kubeconfig ./.kubeconfig logs -l app=ai-rag-service -f --tail=10 2>/dev/null || echo "[HARD_THROTTLED] ai-rag-service scaled to 0 replicas — waiting for auto-recovery..."; sleep 2; done'` Enter

# Pane 3 (Bottom): Clean status banner pane (no username/hostname)
Type `tmux split-window -v -t finops-demo 'PS1="finops-demo$ " bash --norc'` Enter

# Resize each pane explicitly (tmux pane indexes are 0, 1, 2, 3)
Type "tmux resize-pane -t finops-demo:0.0 -y 8" Enter
Type "tmux resize-pane -t finops-demo:0.1 -y 20" Enter
Type "tmux resize-pane -t finops-demo:0.2 -y 15" Enter
Type "tmux resize-pane -t finops-demo:0.3 -y 6" Enter
Type "tmux select-pane -t finops-demo:0.3" Enter

Type "tmux attach -t finops-demo" Enter
Sleep 1s
Type "clear" Enter
Sleep 1s
Show

# 1. Initial healthy state (3/3 pods running, gpt-4o active, HEALTHY)
Type "# [HEALTHY] Baseline: 3/3 best-effort pods running | ACTIVE_MODEL=gpt-4o" Enter
Sleep 5s

# 2. Simulate Soft Breach (>= 80% budget) triggered from Streamlit UI
Hide
Type "uv run python /tmp/inject_spike.py > /dev/null 2>&1" Enter
Show
Type "# [Streamlit UI] Injected 'LLM Prompt Loop Spike (GPT-4o)' -> crosses 80% soft threshold..." Enter
Sleep 45s

# 3. Simulate Hard Breach (>= 100% budget) triggered from Streamlit UI
Hide
Type "uv run python /tmp/inject_spike.py > /dev/null 2>&1" Enter
Show
Type "# [Streamlit UI] Injected second 'LLM Prompt Loop Spike' -> crosses 100% hard threshold (scales best-effort to 0)..." Enter
Sleep 45s

# 4. Simulate Self-Healing Auto-Recovery (< 80% budget) triggered from Streamlit UI
Hide
Type `kubectl --kubeconfig ./.kubeconfig patch tbp team-ml-search-policy --type=merge -p '{"spec":{"monthlyBudgetUsd": 1250.0}}' > /dev/null 2>&1` Enter
Show
Type "# [Streamlit UI] Clicked twice on '+$500 Boost' on TenantBudgetPolicy -> triggers self-healing auto-recovery..." Enter
Sleep 45s

# Clean up tmux session & temp file off-camera
Hide
Type "tmux kill-session -t finops-demo && rm -f /tmp/inject_spike.py" Enter
