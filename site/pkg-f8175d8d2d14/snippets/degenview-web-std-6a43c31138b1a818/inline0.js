
export function wait_async(memory, index, value) {
    const view = new Int32Array(memory.buffer);
    if (typeof Atomics.waitAsync === "function") {
        const result = Atomics.waitAsync(view, index, value);
        return result.async ? result.value : Promise.resolve(result.value);
    }
    return new Promise((resolve) => setTimeout(() => resolve("timed-out"), 16));
}

export function sleep_ms(ms) {
    return new Promise((resolve) => setTimeout(resolve, ms));
}
