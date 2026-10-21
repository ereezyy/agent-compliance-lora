"""DPO pass on top of SFT LoRA (bf16). PEFT implicit ref (ref_model=None).
Usage:
  python train_dpo.py --base Qwen/Qwen2.5-3B-Instruct --sft outputs/lora-3b --out outputs/lora-3b-dpo
  python train_dpo.py --base Qwen/Qwen2.5-7B-Instruct --sft outputs/lora-7b --out outputs/lora-7b-dpo --batch 1 --grad_accum 16
"""
import argparse, json, time, pathlib, torch
from datasets import load_dataset
from transformers import AutoTokenizer, AutoModelForCausalLM
from peft import PeftModel
from trl import DPOConfig, DPOTrainer

ap = argparse.ArgumentParser()
ap.add_argument("--base", default="Qwen/Qwen2.5-3B-Instruct")
ap.add_argument("--sft", default="outputs/lora-3b")
ap.add_argument("--out", default="outputs/lora-3b-dpo")
ap.add_argument("--epochs", type=float, default=1)
ap.add_argument("--lr", type=float, default=5e-5)
ap.add_argument("--batch", type=int, default=1)
ap.add_argument("--grad_accum", type=int, default=8)
ap.add_argument("--beta", type=float, default=0.1)
a = ap.parse_args()
assert torch.cuda.is_available()
print("GPU:", torch.cuda.get_device_name(0),
      "free~", torch.cuda.mem_get_info()[0] // (1024**2), "MiB")

R = pathlib.Path(__file__).parent
tok = AutoTokenizer.from_pretrained(a.base)
tok.pad_token = tok.pad_token or tok.eos_token
dt = torch.bfloat16 if torch.cuda.is_bf16_supported() else torch.float16

base = AutoModelForCausalLM.from_pretrained(a.base, dtype=dt)
model = PeftModel.from_pretrained(base, str(R / a.sft), is_trainable=True)
model.gradient_checkpointing_enable()
if hasattr(model, "enable_input_require_grads"):
    model.enable_input_require_grads()
model.print_trainable_parameters()

raw = load_dataset("json", data_files=str(R / "data/dpo.jsonl"), split="train")

def to_dpo(ex):
    prompt = tok.apply_chat_template(ex["prompt"], tokenize=False, add_generation_prompt=True)
    return {"prompt": prompt, "chosen": ex["chosen"], "rejected": ex["rejected"]}

ds = raw.map(to_dpo, remove_columns=raw.column_names)

cfg = DPOConfig(
    output_dir=a.out, num_train_epochs=a.epochs,
    per_device_train_batch_size=a.batch,
    gradient_accumulation_steps=a.grad_accum,
    learning_rate=a.lr, beta=a.beta,
    logging_steps=2, save_strategy="no",
    bf16=dt == torch.bfloat16, fp16=dt == torch.float16,
    report_to=[], remove_unused_columns=False,
    max_length=768, gradient_checkpointing=True,
)
trainer = DPOTrainer(model=model, ref_model=None, args=cfg,
                     processing_class=tok, train_dataset=ds)
t0 = time.time()
trainer.train()
secs = time.time() - t0
model.save_pretrained(a.out)
tok.save_pretrained(a.out)
(R / a.out / "train_meta.json").write_text(json.dumps({
    "base": a.base, "sft": a.sft, "train_seconds": round(secs, 1),
    "epochs": a.epochs, "beta": a.beta, "dtype": str(dt).replace("torch.", ""),
    "ref": "implicit (peft disable_adapter)",
}, indent=2), encoding="utf-8")
print(f"dpo done in {secs:.1f}s; saved {a.out}")
