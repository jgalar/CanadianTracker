<script lang="ts">
  import { onMount } from 'svelte';
  import uPlot from 'uplot';
  import 'uplot/dist/uPlot.min.css';

  interface Props {
    data: Array<{ time: number; price: number }>;
    width?: number;
    height?: number;
    currentPrice?: number | null;
    allTimeLow?: number | null;
  }

  let { data, width = 150, height = 40, currentPrice = null, allTimeLow = null }: Props = $props();

  let container: HTMLDivElement;
  let chart: uPlot | null = null;

  function createChart() {
    if (!container || data.length === 0) return;

    if (chart) {
      chart.destroy();
    }

    const times = data.map(point => point.time);
    const prices = data.map(point => point.price);

    if (data.length === 1) {
      // Single sample: also draw its price over the previous week, without a
      // dot at the start.
      times.unshift(data[0].time - 60 * 60 * 24 * 7);
      prices.unshift(data[0].price);
    }

    const isAtLow = currentPrice !== null && allTimeLow !== null && currentPrice <= allTimeLow;
    const lineColor = isAtLow ? '#22c55e' : '#6b7280';

    const opts: uPlot.Options = {
      width,
      height,
      cursor: { show: false },
      legend: { show: false },
      axes: [
        { show: false },
        { show: false },
      ],
      series: [
        {},
        {
          stroke: lineColor,
          width: 1.5,
          fill: isAtLow ? 'rgba(34, 197, 94, 0.1)' : 'rgba(107, 114, 128, 0.1)',
          // Hold each price until the next sample, with a dot on each sample.
          paths: uPlot.paths.stepped!({ align: 1 }),
          points: {
            show: true,
            size: 3,
            fill: lineColor,
            filter: () => (data.length === 1 ? [1] : null),
          },
        },
      ],
      scales: {
        x: { time: false },
        y: { auto: true },
      },
    };

    chart = new uPlot(opts, [times, prices], container);
  }

  onMount(() => {
    createChart();
    return () => {
      if (chart) {
        chart.destroy();
      }
    };
  });

  $effect(() => {
    // Re-create chart when data changes
    data;
    if (container) {
      createChart();
    }
  });
</script>

<div bind:this={container} class="sparkline"></div>

<style>
  .sparkline {
    display: inline-block;
  }
  .sparkline :global(.u-wrap) {
    display: block !important;
  }
</style>
