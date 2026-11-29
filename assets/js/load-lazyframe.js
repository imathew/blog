lazyframe(
    '.lazyframe',
    {
        debounce: 100,
        onAppend: function (iframe) {
            if (!iframe.title) {
                var parent = iframe.closest('.lazyframe');
                var vendor = parent && parent.dataset.vendor ? parent.dataset.vendor : 'embedded';
                iframe.title = (parent && parent.dataset.title) || (vendor.charAt(0).toUpperCase() + vendor.slice(1) + ' player');
            }
        }
    }
);
